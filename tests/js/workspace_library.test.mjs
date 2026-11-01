// The library's sidebar and Experiments-page states (workspace_library.js):
// what each copy says and which single action it offers.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const source = fs.readFileSync(path.join(HERE, '../../src/alhazen/cli/assets/workspace_library.js'), 'utf8');
const window = {};
new Function('window', 'document', 'CSS', source)(window, {}, {escape: (s) => s});
const lib = window.WorkspaceLibrary;

const item = (state, extra = {}) => ({
  id: 'dots-1', title: 'Dots', downloadable: true, project: null, job: null,
  disk: {state, path: '/x/dots-1', marker: state === 'absent' ? null : {bundle: 'b1'}, data: {sessions: 0, folders: []}, environment: false},
  ...extra,
});

test('a copy that is not on this machine offers Download', () => {
  assert.equal(lib._stateOf(item('absent')).words, 'Not downloaded');
  assert.equal(lib._actionOf(item('absent')), 'Download');
});

test('a registered current copy offers nothing more; an unregistered one offers Set up', () => {
  assert.equal(lib._actionOf(item('current', {project: 'p1'})), null);
  assert.equal(lib._stateOf(item('current', {project: 'p1'})).words, 'On this machine');
  assert.equal(lib._actionOf(item('current')), 'Set up');
});

test('another revision on disk offers Update; a folder without a marker is checked first', () => {
  assert.equal(lib._actionOf(item('outdated')), 'Update');
  assert.equal(lib._actionOf(item('unknown')), 'Check and set up');
});

test('a running download offers nothing; a conflict asks; a copy without a revision cannot download', () => {
  const busy = item('absent', {job: {status: 'running', stage: 'building'}});
  assert.equal(lib._actionOf(busy), null);
  assert.equal(lib._stateOf(busy).words, 'Building the environment…');
  assert.equal(lib._stateOf(item('outdated', {job: {status: 'conflict'}})).words, 'Needs your answer');
  assert.equal(lib._actionOf(item('absent', {downloadable: false})), null);
});


test('without a library the page keeps asking; a background read is followed closely', () => {
  assert.equal(lib._nextPoll({configured: false, items: []}), 5000);
  assert.equal(lib._nextPoll(null), 5000);
  assert.equal(lib._nextPoll({configured: true, refreshing: true, items: []}), 1500);
  assert.equal(lib._nextPoll({configured: true, refreshing: false, items: [item('absent')]}), 20000);
  assert.equal(lib._nextPoll({configured: true, refreshing: false, items: [item('absent', {job: {status: 'running'}})]}), 1500);
});

test('the list arriving (a connection appeared, a background read ended) is noticed once', () => {
  const none = {configured: false, items: []};
  const reading = {configured: true, refreshing: true, fetched: null, items: []};
  const read = {configured: true, refreshing: false, fetched: 1, items: [item('absent')]};
  assert.equal(lib._arrived(none, reading), false);
  assert.equal(lib._arrived(reading, read), true);
  assert.equal(lib._arrived(none, read), true);
  assert.equal(lib._arrived(read, read), false);
});


// An experiment's place in the library (the marks beside it) and its upload.
const answer = (local, extra = {}) => ({configured: true, items: [], local, uploads: {}, upload: {available: true}, ...extra});

test('each place has its words; nothing is said before the library is read', () => {
  assert.equal(lib._placeOf(answer({p: {state: 'local'}}), 'p').words, 'Only on this machine');
  assert.equal(lib._placeOf(answer({p: {state: 'library'}}), 'p').words, 'In your library');
  assert.equal(lib._placeOf(answer({p: {state: 'shared'}}), 'p').words, 'Shared');
  assert.equal(lib._placeOf(answer({p: {state: 'published'}}), 'p').words, 'Published');
  assert.equal(lib._placeOf(answer({}), 'p'), null);
  assert.equal(lib._placeOf({configured: false, items: []}, 'p'), null);
  assert.equal(lib._placeOf(answer({p: {state: 'local'}}, {uploads: {p: {status: 'running'}}}), 'p').words, 'Uploading…');
});

test('Upload is offered for an experiment only on this machine, again for one uploaded from here', () => {
  assert.equal(lib._uploadActionOf(answer({p: {state: 'local'}}), 'p'), 'upload');
  assert.equal(lib._uploadActionOf(answer({p: {state: 'library', via: 'upload'}}), 'p'), 'again');
  assert.equal(lib._uploadActionOf(answer({p: {state: 'library', via: 'download'}}), 'p'), null);
  assert.equal(lib._uploadActionOf(answer({p: {state: 'local'}}, {upload: {available: false, reason: 'Not available with this library'}}), 'p'), null);
});

test('a copy uploaded from this machine is not offered for download', () => {
  const up = item('absent', {uploaded: true, project: 'p1'});
  assert.equal(lib._actionOf(up), null);
  assert.equal(lib._stateOf(up).words, 'Uploaded from this machine');
});

test('what an upload leaves out is said by reason, environments not named', () => {
  assert.equal(lib._withheldText([{path: '.env', reason: 'secret'}, {path: 'data/a', reason: 'data'}, {path: 'data/b', reason: 'data'}, {path: '.venv/x', reason: 'environment'}]),
    'Left out: .env (credentials); 2 files (session data).');
  assert.equal(lib._withheldText([{path: '__pycache__/x.pyc', reason: 'environment'}]), '');
  assert.equal(lib._sizeText(1, 400), '1 file, 1 kB');
  assert.equal(lib._sizeText(12, 2_500_000), '12 files, 2.5 MB');
});

test('a running upload is followed closely', () => {
  assert.equal(lib._nextPoll(answer({}, {refreshing: false, uploads: {p: {status: 'running'}}})), 1500);
});
