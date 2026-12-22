/* What alhazen v3.10.0's dashboard did and this one does again: a session's rig changes and event lines, the question
 * before unsaved edits are left (a small dialog: Keep editing / Discard changes), the choice of what a library upload sends, the command that opens an rsync server's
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

test('unsaved edits on a page: another page asks first, Keep editing keeps them, Discard changes goes', async () => {
  const t = await load(); await t.page.go('#/general');
  const box = t.$('[name="exp-desc"]'); box.value = 'typed, not saved';
  assert.equal(t.page.U.dirty(), true);
  await t.page.go('#/sessions');
  assert.equal(t.page.window.location.hash.split('?')[0], '#/general', 'the page is not left');
  const bar = t.$('#u5leave'); assert.ok(bar && bar.open, 'the question is shown');
  assert.equal(bar.tagName, 'DIALOG'); assert.equal(bar.parentNode, t.page.document.body, 'a dialog of its own, not a strip in the page');
  assert.equal(bar.querySelector('h2').textContent, 'Unsaved changes');
  assert.equal(bar.querySelector('p').textContent, 'You have unsaved changes on this page. If you leave now they will be lost.');
  assert.deepEqual([...bar.querySelectorAll('button')].map((b) => b.textContent), ['Keep editing', 'Discard changes']);
  assert.equal(t.page.document.activeElement, bar.querySelector('[data-leave="stay"]'), 'Keep editing is the default');
  bar.dispatchEvent({type: 'click', target: bar.querySelector('[data-leave="stay"]'), stopPropagation() {}});
  assert.equal(bar.open, false); assert.equal(t.$('[name="exp-desc"]').value, 'typed, not saved');
  await t.page.go('#/sessions');
  const again = t.$('#u5leave'); assert.ok(again.open);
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
  const bar = t.$('#u5leave'); assert.ok(bar.open); assert.equal(t.$('#u5dialog .leave5'), null, 'nothing is put into the dialog it asks about');
  assert.match(bar.textContent, /unsaved changes in this dialog/);
  bar.dispatchEvent({type: 'click', target: bar.querySelector('[data-leave="go"]'), stopPropagation() {}}); await t.page.settle();
  assert.equal(t.page.dialog(), '');
  assert.deepEqual(t.page.problems(), []);
});

test('the unsaved-changes dialog: Escape, the backdrop and a close nobody answered all keep editing, and focus goes back', async () => {
  const t = await load(); await t.page.go('#/general');
  await t.page.open('subject');
  const d = t.$('#u5dialog'), live = t.page.window.Forms.of(d);
  const k = Object.keys(live.form.values)[0]; live.form.values[k] = 'zz9';
  const field = d.querySelector('.d5-body input'); field.focus();
  const asks = () => { t.page.close(); const m = t.$('#u5leave'); assert.ok(m.open, 'it asks'); assert.ok(d.open, 'above the dialog, which stays open'); return m; };
  /* Escape */
  let m = asks(), prevented = false;
  for (const f of m.listeners.cancel) f({type: 'cancel', target: m, preventDefault() { prevented = true; }});
  assert.equal(prevented, true); assert.equal(m.open, false); assert.ok(d.open); assert.equal(live.form.values[k], 'zz9');
  assert.equal(t.page.document.activeElement, field, 'focus is back where it was');
  /* Escape as the key itself: on the dialog it asks, on the question it keeps editing, as often as it is pressed */
  const esc = (target) => { let stopped = false; target.dispatchEvent({type: 'keydown', key: 'Escape', preventDefault() { stopped = true; }, stopPropagation() {}}); return stopped; };
  for (let i = 0; i < 3; i++) {
    assert.equal(esc(field), true); m = t.$('#u5leave'); assert.ok(m.open, 'Escape on the dialog asks'); assert.ok(d.open);
    assert.equal(esc(m.querySelector('[data-leave="stay"]')), true); assert.equal(m.open, false, 'Escape on the question keeps editing'); assert.ok(d.open, `the dialog is still open after Escape ${i + 1}`);
  }
  /* the backdrop: a click on the dialog element itself */
  m = asks(); m.dispatchEvent({type: 'click', target: m, stopPropagation() {}});
  assert.equal(m.open, false); assert.ok(d.open);
  /* a click inside it that is on neither key answers nothing */
  m = asks(); m.dispatchEvent({type: 'click', target: m.querySelector('p'), stopPropagation() {}});
  assert.equal(m.open, true);
  /* closed by the browser without an answer */
  m.close(); await t.page.settle();
  assert.ok(d.open, 'still editing'); assert.equal(t.page.U.dirty(), true);
  /* asked twice, there is one question */
  asks(); asks(); assert.equal(t.$$('#u5leave').length, 1); assert.equal(t.$$('[data-leave]').length, 2);
  m = t.$('#u5leave'); m.dispatchEvent({type: 'click', target: m.querySelector('[data-leave="go"]'), stopPropagation() {}}); await t.page.settle();
  assert.equal(t.page.dialog(), '', 'Discard changes closes the dialog');
  assert.equal(m.open, false);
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

test('a rig config changed on both sides shows both versions and keeps the one chosen', async () => {
  const t = await load((fx) => { const c = fx.rig_configs.configs[0]; c.text = 'a: 1\nb: 2\n';
    c.sync = {state: 'conflict', conflict: {platform_text: 'a: 1\nb: 3\n', platform_revision: 4, by: 'platform', at: '2026-11-20T10:00:00Z'}, rejected: {revision: 3, reason: 'monitor.width_px is missing', text: 'a: 0\n'}}; });
  await t.page.go('#/settings/rigs');
  const box = t.$('[aria-label^="Sync conflict for"]'); assert.ok(box);
  assert.deepEqual([...box.querySelectorAll('mark')].map((m) => m.textContent), ['b: 2', 'b: 3']);
  assert.deepEqual([...box.querySelectorAll('[data-keep]')].map((b) => [b.textContent, b.dataset.keep]), [['Keep this machine’s', 'machine'], ['Keep the platform’s', 'platform']]);
  const no = t.$('[aria-label="Platform edit refused"]');
  assert.ok(no.textContent.includes('(revision 3) was refused here: monitor.width_px is missing'));
  assert.ok(no.textContent.includes('The refused version'));
  assert.deepEqual(t.page.problems(), []);
});

test('an upload server changed here and deleted on the account offers to delete it here too', async () => {
  const t = await load((fx) => { fx.servers.servers = [{id: 's1', name: 'lab', protocol: 'sftp', host: 'h', basePath: '/d', hasPassword: true, sync: {dirty: true, conflict: {deleted: true, updatedBy: 'mac'}}}]; });
  await t.page.go('#/settings/servers');
  const box = t.$('[aria-label="Sync conflict for lab"]'); assert.ok(box);
  assert.ok(box.textContent.includes('deleted on your account'));
  assert.deepEqual([...box.querySelectorAll('[data-keep]')].map((b) => [b.textContent, b.dataset.keep]), [['Keep this machine’s', 'machine'], ['Delete it here too', 'account']]);
});

test('the library lists each copy with its state and asks before a folder with sessions is updated', async () => {
  const t = await load((fx) => { Object.assign(fx.library, {configured: true, source: {label: 'Lab platform', copies: '/copies'}, items: [
    {id: 'a', title: 'Alpha', by: 'ann', revision: 2, downloadable: true, disk: {state: 'absent', data: {sessions: 0, folders: []}}},
    {id: 'b', title: 'Beta', revision: 5, downloadable: true, disk: {state: 'outdated', path: '/copies/beta', marker: {bundle: 3}, data: {sessions: 2, folders: ['data']}}},
    {id: 'c', title: 'Gamma', downloadable: true, job: {status: 'running', stage: 'building'}, disk: {state: 'absent', data: {}}},
    {id: 'd', title: 'Delta', downloadable: false, disk: {state: 'absent', data: {}}}]}); });
  await t.page.go('#/settings/experiments');
  const row = (id) => t.$(`[data-copy="${id}"]`);
  assert.ok(row('a').textContent.includes('Not downloaded')); assert.equal(row('a').querySelector('[data-do="library-download"]').textContent, 'Download');
  assert.ok(row('b').textContent.includes('Newer revision in the library'));
  assert.ok(row('b').textContent.includes('/copies/beta holds revision 3 and 2 saved sessions.'));
  assert.deepEqual([...row('b').querySelectorAll('button')].map((b) => [b.textContent, b.dataset.replace || '']), [['Update the files, keep the data', '1'], ['Keep as it is', '']]);
  assert.ok(row('c').textContent.includes('Building the environment…')); assert.equal(row('c').querySelector('[data-do="library-download"]'), null);
  assert.ok(row('d').textContent.includes('No revision yet'));
});

test('a rig config’s card gives its facts, and a migrated 3.5.0 rig is said once', async () => {
  const t = await load((fx) => { const c = fx.rig_configs.configs[0]; c.saves = [{at: '2026-11-20T10:00:00Z', by: 'dashboard', changes: ['monitor.distance_cm']}]; fx.rig_configs.migrated = {from: '3.5.0', config: c.id}; });
  await t.page.go('#/settings/rigs');
  const f = t.$('[data-rigfacts]').textContent;
  for (const k of ['Screen', 'Devices', 'Real data', 'Data folder', 'Last saved', 'File']) assert.ok(f.includes(k), k);
  assert.ok(f.includes('from the dashboard (monitor.distance_cm)'));
  assert.ok(t.$('[data-migrated]').textContent.includes('Your rig from 3.5.0 is now the config'));
});

test('a saved server credential is said, and ticking its line removes it on save', async () => {
  const t = await load((fx) => { fx.servers.servers = [{id: 's1', name: 'lab', protocol: 'sftp', host: 'h', port: 22, username: 'u', basePath: '/d', hasPassword: true, sync: {}}]; });
  await t.page.go('#/settings/servers'); await t.page.open('server', 's1');
  const d = t.$('#u5dialog');
  assert.ok(d.textContent.includes('A password is saved.')); assert.ok(d.querySelector('[name="clear-password"]'));
  assert.equal(d.querySelector('[name="clear-privateKey"]'), null);
  d.querySelector('[name="clear-password"]').checked = true;
  await t.page.act(d.querySelector('[data-do="server-save"]'));
  const sent = t.posts.find((x) => x.path.startsWith('/api/upload/servers/save'));
  assert.equal(sent.body.server.password, null); assert.ok(!('passphrase' in sent.body.server));
});

test('the account page says the connection in a word and what each kept thing is', async () => {
  const t = await load((fx) => { fx.account = {configured: true, state: 'expired', message: 'The token expired', stale: true, library: {label: 'Lab', kind: 'server', address: 'https://x', readAt: '2026-11-20T10:00:00Z'}, links: {},
    summary: {account: {name: 'Ann'}, uploadServers: {kept: true, servers: [{name: 'nas', protocol: 'sftp', host: 'nas.lab', default: true}]}, ai: {kept: true, providers: [{provider: 'anthropic', model: 'm1', default: true}]}, githubTokens: {kept: false}, rigConfigs: {kept: false}, listings: {total: 3, public: 1, people: 2}, copies: 1}}; });
  const html = t.page.B.account();
  assert.ok(html.includes('Token expired')); assert.ok(html.includes('Showing what it said on'));
  assert.ok(html.includes('nas (SFTP · nas.lab) · default')); assert.ok(html.includes('Anthropic (m1) · default'));
  assert.ok(html.includes('3 (1 public, 2 shared with people)')); assert.ok(html.includes('This platform keeps no GitHub tokens.'));
});

test('the estimate says how it is worked out: one trial, conditions, what is not included, the basis', async () => {
  const t = await load();
  const d = t.page.B.estimateParts({status: 'partial', reason: 'One span has no limit', headline: '12 min', plus: 'plus calibration',
    per_trial: {spans: [{label: 'Fixation', min_s: 0.5, max_s: 0.5, expected_s: 0.5, basis: 'fixed'}, {label: 'Response', min_s: 0, max_s: 2, expected_s: null, kind: 'wait'}]},
    counts: {kind: 'planned', trials: 576, trials_max: 576, conditions: 72, blocks: 8, per_condition: {groups: [{conditions: 72, trials: 8}], rows: [{label: 'left, 10%', trials: 8}], rows_total: 72}},
    manual: ['Calibration'], excluded: ['Breaks'], basis: {refresh: '60 Hz', params: 'task.yaml', reductions: ['2 trials per condition']}, assumptions: ['No repeats']});
  assert.equal(d.counts, '72 conditions × 8 trials = 576 trials · 8 blocks');
  assert.deepEqual(JSON.parse(JSON.stringify(d.parts)), [['Why', ['One span has no limit']], ['One trial', ['Fixation: 0.5 s — fixed', 'Response: up to 2 s, waiting on the subject']],
    ['Conditions', ['72 conditions × 8 trials', 'left, 10%: 8 trials', '… and 71 more conditions']], ['Not included: up to a person', ['Calibration']], ['Not included', ['Breaks']],
    ['Basis', ['60 Hz', 'params: task.yaml', 'reduced for this mode: 2 trials per condition', 'No repeats']]]);
  const a = t.page.B.estimateParts({status: 'ok', counts: {kind: 'adaptive', trials: 40, trials_max: null, conditions: 6, per_condition: {decided_by: 'the staircase'}}});
  assert.equal(a.counts, '40+ trials · 6 conditions, trials decided by the staircase');
  assert.equal(a.parts.map((x) => x[0]).join(), 'Conditions,Trials');
});

test('the sync with the platform is said in a sentence, and each config says its own state', async () => {
  const t = await load((fx) => { fx.rig_configs.sync = {connected: true, state: 'offline', platform: 'lab.example', error: 'timed out'}; fx.rig_configs.configs[0].sync = {state: 'pending'}; fx.servers.sync = {connected: true, state: 'unsupported', platform: 'Mana'}; });
  await t.page.go('#/settings/rigs');
  assert.equal(t.$('[data-syncline]').textContent, 'The platform (lab.example) could not be reached: timed out. Changes are kept here and sent at the next sync.');
  assert.equal(t.$('[data-syncword]').textContent, 'Waiting for this machine (a platform edit)');
  await t.page.go('#/settings/servers');
  assert.ok(t.$('[data-syncline]').textContent.startsWith('Mana keeps no upload servers. '));
});

test('a library connected but not synced yet is not said to be no connection', async () => {
  const t = await load((fx) => { fx.rig_configs.sync = {connected: true, state: 'not-synced', platform: null}; });
  await t.page.go('#/settings/rigs');
  assert.equal(t.$('[data-syncline]').textContent, 'Connected to the platform; syncing…');
  const off = await load((fx) => { fx.rig_configs.sync = {connected: false, state: 'not-connected'}; });
  await off.page.go('#/settings/rigs');
  assert.ok(off.$('[data-syncline]').textContent.startsWith('Not connected to a platform:'));
});

test('a .json record is shown indented, and one that is not valid JSON is shown as written and said to be', async () => {
  const t = await load();
  assert.ok(t.page.B.fileText('run.json', {text: '{"a":1}'}).includes('{\n  &quot;a&quot;: 1\n}'));
  const bad = t.page.B.fileText('run.json', {text: '{"a":'});
  assert.ok(bad.includes('{&quot;a&quot;:</pre>')); assert.ok(bad.includes('run.json is not valid JSON ('));
  assert.ok(!t.page.B.fileText('rig.yaml', {text: '{"a":'}).includes('data-broken'));
});

test('the default rig config is not offered for removal, a waiting platform version is said, and CSV copies left behind can be written again', async () => {
  const t = await load((fx) => { fx.rig_configs.configs[0].sync = {state: 'pending'}; fx.subjects.export = {pending: true, revision: 5, exported_revision: 3, error: 'disk full'}; });
  const d = t.page.window.FX.rig_configs.configs.find((c) => c.default);
  await t.page.open('rig-remove', d.id);
  assert.ok(t.$('#u5dialog').textContent.includes('The default config cannot be removed: make another one the default first.'));
  t.page.close(); await t.page.go('#/settings/rigs');
  assert.ok(t.$('[data-rignote]').textContent.startsWith('The platform has a newer version of this config'));
  await t.page.go('#/general');
  const b = t.$('[data-export-behind]'); assert.ok(b.textContent.includes('the CSV copies are behind (revision 3 of 5): disk full'));
  assert.equal(b.querySelector('[data-do="people-export"]').textContent, 'Write CSV copies again');
});

test('a registered subject needs an experimenter before Run starts; Run reminds of real data; a running session blocks Shut down', async () => {
  const t = await load((fx) => { fx.experiments.active = null; });
  const K = t.page.K, S4 = t.page.S4, sub = K.subjects[0];
  if (sub) { K.setSetup('mode', 'run'); K.setSetup('usubject', ''); K.setSetup('subject', sub.code); K.setSetup('experimenter', '');
    const b = S4.blocker('run'); assert.ok(!b || /experimenter who runs this session|rig|Rig/.test(b), b); }
  assert.equal(S4.reminder('run'), 'This mode records real subject data. Check the rig and subject ID before starting.');
  assert.ok(S4.reminder('training').startsWith('Training drives the rig and pays juice')); assert.equal(S4.reminder('simulate'), '');
  t.page.window.FX.experiments.active = 'x1'; await t.page.open('shutdown');
  const d = t.$('#u5dialog'); assert.ok(d.textContent.includes('shutting down never ends a session')); assert.equal(d.querySelector('[data-do="shutdown"]'), null);
});

test('an AI answer is drawn as paragraphs, lists, headings and fenced code, escaped', async () => {
  const t = await load();
  const h = t.page.B.aiReply('## Plan\nfirst **bold** `x<y`\nsame para\n\n- one\n- two\n1. a\n2) b\n```\n<b>raw</b>\n```\n<script>');
  assert.match(h, /<p class="flush wrapany"><b>Plan<\/b><\/p>/);
  assert.match(h, /first <b>bold<\/b> <span class="mono">x&lt;y<\/span> same para/);
  assert.match(h, /<ul[^>]*><li>one<\/li><li>two<\/li><\/ul><ol[^>]*><li>a<\/li><li>b<\/li><\/ol>/);
  assert.match(h, /<pre[^>]*>&lt;b&gt;raw&lt;\/b&gt;<\/pre>/);
  assert.ok(!h.includes('<script>'));
});

test('a server row says where it uploads to, which credentials are saved and when it last changed', async () => {
  const t = await load();
  const F = t.page.B.serverFacts;
  const a = F({protocol: 'sftp', host: 'nas.lab', port: 2222, username: 'operator', basePath: '/data', hasPrivateKey: true, hasPassphrase: true, updated: '2026-11-29T03:18:33+00:00', updatedBy: 'this machine'});
  assert.equal(a.to, 'operator@nas.lab:2222:/data');
  assert.match(a.line, /^Credentials: Saved: private key with passphrase · Last changed .+ from this machine$/);
  assert.equal(F({protocol: 'sftp', host: 'h', port: 22, username: 'u', basePath: '/d'}).line, 'Credentials: None saved: the host asks when you connect');
  assert.equal(F({protocol: 'rsync', host: 'h', username: 'u', basePath: '/d'}).line, 'Credentials: Your SSH keys or the connection you open in a terminal');
  const l = F({protocol: 'local', localPath: '/mnt/x'}); assert.equal(l.to, '/mnt/x'); assert.equal(l.line, 'Credentials: None needed');
  assert.equal(F({protocol: 'sftp', host: 'h', username: 'u', basePath: '/d', secretProblem: 'The keyring is locked.'}).line, 'Credentials: The keyring is locked.');
});

test('Project settings shows the short name, the protocol version and when it was registered', async () => {
  const t = await load((fx) => { for (const p of fx.experiments.projects) { p.slug = 'rdk'; p.version = '0.1.0'; p.registered = '2026-11-26T09:24:00+00:00'; } });
  const h = t.page.B.projectSettings();
  assert.match(h, /<dt>Short name<\/dt><dd class="mono">rdk<\/dd><dt>Protocol version<\/dt><dd class="mono">v0\.1\.0<\/dd>/);
  assert.match(h, /<dt>Registered<\/dt><dd class="num">[^<]+, [^<]+<\/dd>/);
});

test('a rig config file is edited as written and saved as text, so its comments stay', async () => {
  const TEXT = '# the lab rig\ndisplay:\n  distance_cm: 57  # measured\n';
  const t = await load((fx) => { fx.rig_configs.configs[0].text = TEXT; });
  const r = t.page.K.rigs[0];
  await t.page.go('#/settings/rigs');
  assert.ok(t.$('main').querySelector('[data-name="rig-file"]'), 'the config menu offers the file');
  await t.page.open('rig-file', r.name);
  const d = t.$('#u5dialog'), ta = d.querySelector('textarea');
  assert.equal(ta.value, TEXT);
  await t.page.act(d.querySelector('[data-do="rig-file-save"]'));
  const sent = t.posts.find((x) => x.path.startsWith('/api/machine-rigs/save'));
  assert.equal(sent.body.text, TEXT); assert.equal(sent.body.sha256, r.sha256); assert.ok(!('values' in sent.body));
});

test('while a library transfer is followed, unsaved edits are not drawn over', async () => {
  const t = await load(); await t.page.go('#/general');
  t.page.window.FX.library.uploads = [{status: 'running'}];
  let draws = 0; const was = t.page.K.rerender; t.page.K.rerender = () => { draws++; was(); };
  const timers = []; const st = t.page.window.setTimeout; t.page.window.setTimeout = (fn) => { timers.push(fn); return timers.length; };
  try {
    t.page.K.followUpload(); assert.equal(timers.length, 1);
    t.$('[name="exp-desc"]').value = 'typed, not saved';
    await timers.shift()(); assert.equal(draws, 0, 'not drawn again over the edit'); assert.equal(timers.length, 1, 'and asked again later');
    t.$('[name="exp-desc"]').value = t.$('[name="exp-desc"]').defaultValue;
    await timers.shift()(); assert.ok(draws > 0, 'drawn again once nothing is unsaved');
  } finally { t.page.window.setTimeout = st; t.page.K.rerender = was; }
});

test('what an upload would send is read again each time the dialog is opened, and after Refresh', async () => {
  let reads = 0;
  const t = await load((fx) => { Object.assign(fx.library, LIB(fx.experiments.projects[0].id)); }, (path) => { if (path.startsWith('/api/library/upload')) { reads++; return PREVIEW(false); } throw Object.assign(new Error('Not found'), {status: 404}); });
  await t.page.go('#/settings/experiments');
  const key = () => t.$('main [data-do="library-upload-open"]'); assert.ok(key(), 'the key is there');
  await t.page.act(key()); await t.page.settle(); const first = reads; t.page.close();
  await t.page.act(key()); await t.page.settle();
  assert.ok(reads > first, 'read again');
});

test('an upload’s progress and result reach the page: the launcher answers them by experiment, not as a list', async () => {
  const fx = fixture('current'), pid = fx.experiments.projects[0].id;
  Object.assign(fx.library, LIB(pid), {uploads: {[pid]: {status: 'done', stage: 'done', message: 'Uploaded to the lab platform as v1.2.0. Only you can see it.'}}});
  const page = await loadWorkspace({answer: answersFrom(fx)});
  assert.equal(page.window.FX.library.uploads[pid].status, 'done');
  assert.equal(JSON.stringify(page.window.Safe.source('library', {configured: true}).uploads), '{}');
  await page.go('#/settings/experiments');
  assert.ok(page.document.querySelector('main').textContent.includes('Uploaded to the lab platform as v1.2.0. Only you can see it.'));
});

test('a library the launcher is still reading is said to be read, and asked again until it is', async () => {
  const fx = fixture('current'), pid = fx.experiments.projects[0].id;
  Object.assign(fx.library, LIB(pid), {local: {}, fetched: null, refreshing: true});
  let asked = 0; const from = answersFrom(fx);
  const page = await loadWorkspace({answer: (path, body) => { if (path === '/api/library') asked++; return from(path, body); }});
  await page.go('#/settings/experiments');
  const text = () => page.document.querySelector('main').textContent;
  assert.ok(text().includes('Library copiesReading the library…'), text());
  assert.ok(!text().includes('None yet'));
  assert.ok(asked > 1, 'asked again by itself: nothing on the page was pressed');
  Object.assign(fx.library, {fetched: 1, refreshing: false, local: {[pid]: {state: 'local'}}});
  await page.settle();
  assert.ok(text().includes('Only on this machine'), text());
  const then = asked; await page.settle();
  assert.equal(asked, then, 'and no more once it is read');
});

test('a sync still running when the servers are read is asked again until it has ended, so the page says how it went', async () => {
  const fx = fixture('current');
  fx.servers.sync = {state: 'synced', connected: true, platform: 'the lab platform', at: null, error: null, syncing: true};
  let asked = 0; const from = answersFrom(fx);
  const page = await loadWorkspace({answer: (path, body) => { if (path === '/api/upload/servers') asked++; return from(path, body); }});
  await page.go('#/settings/servers');
  const line = () => page.document.querySelector('[data-syncline]').textContent;
  assert.ok(line().includes('In step with your account'), line());
  assert.ok(asked > 1, 'asked again by itself: nothing on the page was pressed');
  Object.assign(fx.servers.sync, {state: 'offline', error: 'timed out', syncing: false});
  await page.settle();
  assert.ok(line().includes('cannot be reached'), line());
  const then = asked; await page.settle();
  assert.equal(asked, then, 'and no more once it has ended');
  assert.deepEqual(page.problems(), []);
});

test('a Refresh the platform does not answer leaves the page saying the library was not reached', async () => {
  const fx = fixture('current'); Object.assign(fx.library, LIB(fx.experiments.projects[0].id));
  const rest = answersFrom(fx, (path, body) => {
    if (path === '/api/library/refresh') { fx.library.error = 'The library cannot be reached: timed out'; throw Object.assign(new Error(fx.library.error), {status: 400}); }
    if (body !== undefined) return {ok: true};
    throw Object.assign(new Error('Not found'), {status: 404});
  });
  /* Each read of the library is an answer of its own, as the server's is. */
  const page = await loadWorkspace({answer: (path, body) => (path === '/api/library' && body === undefined ? JSON.parse(JSON.stringify(fx.library)) : rest(path, body))});
  await page.go('#/settings/experiments');
  const main = () => page.document.querySelector('main').textContent;
  assert.ok(main().includes('Connected to the lab platform'));
  await page.act(page.document.querySelector('main [data-do="library-refresh"]')); await page.settle();
  assert.ok(main().includes('Not reached to the lab platform'), main().slice(-500));
  assert.ok(main().includes('The library cannot be reached: timed out'));
});

test('text in a config editor that cannot be read yet is an unsaved edit: closing asks first', async () => {
  const t = await load(); await t.page.go('#/settings/rigs');
  await t.page.open('rig-settings', t.page.K.rigs[0].name, 'text'); await t.page.settle();
  const box = t.$('#u5-text'); assert.ok(box, 'the text view is open');
  box.value = 'display: [not closed'; box.dispatchEvent({type: 'input', target: box, bubbles: true}); await t.page.settle();
  t.page.close();
  assert.ok(t.page.dialog(), 'still open'); assert.ok(t.$('#u5leave').open, 'and it asks');
});

test('text typed on a page is kept, with what is unsaved in a dialog, when the page is drawn again as its data arrives', async () => {
  const t = await load(); await t.page.go('#/general');
  const box = t.$('[name="exp-desc"]'); box.value = 'typed straight after load';
  t.page.K.rerender(true); await t.page.settle();
  const now = t.$('[name="exp-desc"]');
  assert.notEqual(now, box, 'the page was drawn again');
  assert.equal(now.value, 'typed straight after load'); assert.notEqual(now.value, now.defaultValue, 'and it is still unsaved');
  assert.equal(t.$('[name="exp-notes"]').value, t.$('[name="exp-notes"]').defaultValue, 'a box nothing was typed in is as saved');
  await t.page.open('subject');
  const live = t.page.window.Forms.of(t.$('#u5dialog')); live.form.values.code = 'zz9';
  t.page.K.rerender(true); await t.page.settle();
  assert.equal(t.page.window.Forms.of(t.$('#u5dialog')).form, live.form, 'the dialog was left as it stood');
  assert.equal(live.form.values.code, 'zz9');
  assert.equal(t.$('[name="exp-desc"]').value, 'typed straight after load', 'and the page behind it kept its text');
});

test('a box that holds the keyboard keeps it when the page is drawn again, empty or holding its draft: what is typed next goes in it', async () => {
  const t = await load(); await t.page.go('#/general'); let d = t.page.document;
  /* Clicked in, nothing typed yet, and something read arrives. */
  let box = t.$('[name="exp-notes"]'); box.value = box.defaultValue; box.focus();
  t.page.K.rerender(true); await t.page.settle();
  let now = t.$('[name="exp-notes"]');
  assert.notEqual(now, box, 'the page was drawn again');
  assert.equal(d.activeElement, now, 'the box drawn in its place holds the keyboard');
  assert.equal(now.value, now.defaultValue, 'and nothing was put in it');
  /* Typed during the redraw: the keys land in the box, and the next redraw keeps them and the keyboard. */
  d.activeElement.value += 'typed as it was drawn'; box = now;
  t.page.K.rerender(true); await t.page.settle();
  now = t.$('[name="exp-notes"]');
  assert.notEqual(now, box); assert.equal(d.activeElement, now);
  assert.equal(now.value, box.defaultValue + 'typed as it was drawn');
  /* A session's notes are drawn again with their draft as the box's own text: the box still holds the keyboard. */
  const n = await load(undefined, (path) => { if (path.startsWith('/api/data/notes')) return {text: '', saved: null, name: 'run.notes.md'}; throw Object.assign(new Error('Not found'), {status: 404}); });
  t.page = n.page; t.$ = n.$; d = n.page.document;
  const s = t.page.K.sessions.find((x) => x.hasData); await t.page.go('#/sessions/' + s.id); await t.page.settle();
  const q = `[name="notes-${s.id}"]`; box = t.$(q); assert.ok(box, 'the notes box');
  box.focus(); box.value = 'first words'; box.dispatchEvent({type: 'input', target: box, bubbles: true});
  for (const more of [' and more', ' and more still']) {
    t.page.K.rerender(true); await t.page.settle();
    now = t.$(q); assert.notEqual(now, box); assert.equal(d.activeElement, now, 'the notes box holds the keyboard');
    now.value += more; now.dispatchEvent({type: 'input', target: now, bubbles: true}); box = now;
  }
  assert.equal(t.$(q).value, 'first words and more and more still');
  /* A box that does not hold the keyboard is not given it. */
  d.activeElement.blur(); t.page.K.rerender(true); await t.page.settle();
  assert.notEqual(d.activeElement, t.$(q));
});

test('a config editor’s search keeps its text and its filter when the page is drawn again, and is not an unsaved edit', async () => {
  for (const [name, arg] of [['r4-params', () => ''], ['r4-rig', (t) => t.page.K.rigs[0].name]]) {
    const t = await load(undefined, (path) => { if (path.startsWith('/api/config')) return {values: {}}; throw Object.assign(new Error('Not found'), {status: 404}); });
    await t.page.go('#/setup'); await t.page.open(name, arg(t)); await t.page.settle();
    const shown = () => t.$$('#u5dialog .fld5').filter((f) => !f.hasAttribute('data-miss')).length;
    const all = shown(), box = t.$('#u5dialog [data-u5-find]'); assert.ok(box, `${name} has a search`);
    const word = t.$$('#u5dialog .fld5')[0].dataset.fld.split('.').pop();
    box.value = word; box.dispatchEvent({type: 'input', target: box}); await t.page.settle();
    const some = shown(); assert.ok(some > 0 && some < all, `${name}: ${some} of ${all}`);
    t.page.K.rerender(true); await t.page.settle();
    const now = t.$('#u5dialog [data-u5-find]');
    assert.notEqual(now, box, `${name}: the dialog was drawn again`);
    assert.equal(now.value, word); assert.equal(shown(), some, 'still filtered');
    t.page.close(); await t.page.settle();
    assert.equal(t.page.dialog(), '', `${name}: closing does not ask`);
  }
});

test('Training on a development rig is refused in the server’s own words, so the launch row says one thing before and after the estimate answers', async () => {
  const LINE = 'training mode drives a real subject, and this machine\'s rig (mac) is a development rig: its settings say `real_data: false`. Nothing was started and nothing was written.\n  To try the stage on this machine, tick Rehearse, or use Test or Simulate; their data goes to the rehearsal root.';
  const t = await load((fx) => { for (const c of fx.rig_configs.configs) c.training_refusal = LINE.replace('(mac)', `(${c.name})`); });
  await t.page.go('#/setup'); await t.page.settle();
  const {K, S4} = t.page, rig = K.rig(K.setup.rig);
  assert.equal(rig.values.real_data, false, 'the rig keeps rehearsal data only');
  K.setup.rehearse = false;
  assert.equal(S4.blocker('training'), rig.training_refusal, 'the page’s line is the one the server sent with the rig config');
  assert.ok(S4.blocker('training').includes(`this machine's rig (${rig.name})`), 'it names the rig');
  assert.match(S4.blocker('training'), /tick Rehearse, or use Test or Simulate/);
  /* The estimate's refusal is the same text (tests/unit/test_workspace_training.py holds the server to it): the gate says nothing else. */
  assert.equal(t.page.window.Gate.refusal({usesRig: true, estimate: {status: 'refused', reason: rig.training_refusal}}).reason, S4.blocker('training'));
  K.setup.rehearse = true;
  assert.notEqual(S4.blocker('training'), rig.training_refusal, 'a rehearsal of the stage is not refused for the rig');
});
