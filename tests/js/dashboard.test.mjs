/* The dashboard page as a whole, read as text: every action a control names
 * has a handler, every dialog a control opens exists, every route the page
 * calls is one the server answers, and every route the server answers is
 * reached from the page (so nothing the backend can do is left without a
 * control). The scripts themselves run in a browser; these checks hold the
 * wiring between them together. */

import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { test } from 'node:test';

const ASSETS = new URL('../../src/alhazen/cli/assets/', import.meta.url);
const CLI = new URL('../../src/alhazen/cli/', import.meta.url);
const names = readdirSync(ASSETS).filter((n) => /^workspace_.*\.js$/.test(n));
const source = Object.fromEntries(names.map((n) => [n, readFileSync(new URL(n, ASSETS), 'utf8')]));
const all = Object.values(source).join('\n');
const server = readFileSync(new URL('dashboard.py', CLI), 'utf8');

const found = (text, pattern) => [...new Set([...text.matchAll(pattern)].map((m) => m[1]))].sort();

test('the page loads only scripts and stylesheets the server serves', () => {
  const boot = source['workspace_boot.js'];
  const list = /const SCRIPTS = \[([^\]]*)\]/.exec(boot);
  assert.ok(list, 'workspace_boot.js lists its scripts');
  for (const name of found(list[1], /'([a-z_]+)'/g)) {
    assert.ok(names.includes(`workspace_${name}.js`), `workspace_${name}.js exists`);
    assert.ok(server.includes(`"/workspace_${name}.js"`), `workspace_${name}.js is served`);
  }
  const html = readFileSync(new URL('workspace.html', ASSETS), 'utf8');
  for (const sheet of found(html, /href="(workspace_[a-z_]+\.css)"/g)) {
    assert.ok(server.includes(`"/${sheet}"`), `${sheet} is served`);
  }
  assert.doesNotMatch(html, /style=|<style|<script>/, 'the page has no inline style or script (its CSP refuses them)');
});

test('no script writes an inline style attribute (the CSP refuses it)', () => {
  for (const [name, text] of Object.entries(source)) {
    assert.doesNotMatch(text, /<[a-z][^>`]* style="/, `${name} writes style="…" into markup`);
  }
});

test('every backend action a control names has a handler', () => {
  const actions = source['workspace_actions.js'];
  const handled = new Set(found(actions, /^\s{4}'?([a-z][a-z0-9-]*)'?: async /gm));
  const named = new Set([
    ...found(all, /data-do="([a-z0-9-]+)"/g),
    ...found(all, /done\('[^']*', (?:'[^']*'|`[^`]*`), '[^']*', '([a-z0-9-]+)'/g),
    ...found(all, /\bdoIt\('([a-z0-9-]+)'/g),
  ]);
  assert.ok(named.size > 20, 'the controls name their actions');
  const missing = [...named].filter((n) => !handled.has(n));
  assert.deepEqual(missing, []);
});

test('every dialog a control opens is defined', () => {
  const dialogs = source['workspace_dialogs.js'] + source['workspace_ui.js'];
  const defined = new Set([
    ...found(dialogs, /D\['([a-z0-9-]+)'\] = /g),
    ...found(dialogs, /D\.([a-zA-Z0-9]+) = /g),
    // The launch row's two pop-outs are opened the same way.
    ...found((/const POPS = \{(.*)/.exec(dialogs) || ['', ''])[1], /'([a-z0-9-]+)': \[/g),
  ]);
  const opened = [...new Set([
    ...found(all, /data-act="open" data-name="([a-z0-9-]+)"/g),
    ...found(all, /\bkey\((?:'[^']*'|`[^`]*`), '([a-z0-9-]+)'/g),
    ...found(all, /K\.open\('([a-z0-9-]+)'/g),
  ])];
  assert.ok(opened.length > 20);
  assert.deepEqual(opened.filter((n) => !defined.has(n)), []);
});

test('every route the page calls is answered, and every route answered is reached from the page', () => {
  const answered = new Set(found(server, /path (?:==|in) \(?"(\/api\/[a-z0-9\/_-]+)"/g));
  for (const prefix of found(server, /path\.startswith\("(\/api\/[a-z0-9\/_-]+)"\)/g)) answered.add(prefix);
  const called = found(all, /['`"](\/api\/[a-z0-9\/_-]+)/g).map((p) => p.replace(/\/$/, ''));
  const known = (p) => answered.has(p) || [...answered].some((a) => p.startsWith(a) || a.startsWith(p + '/'));
  assert.deepEqual(called.filter((p) => !known(p)), [], 'routes the page calls that the server does not answer');
  const reached = (a) => called.some((p) => p === a || p.startsWith(a) || a.startsWith(p + '/'));
  const unreached = [...answered].filter((a) => !reached(a)).sort();
  assert.deepEqual(unreached, [], 'routes the server answers that no control reaches');
});

test('option lists keep labels only where the backend gives the values', () => {
  const options = source['workspace_options.js'];
  assert.match(options, /O\.bySchema = /);
  assert.match(source['workspace_boot.js'], /\/api\/machine-rig\/schema/);
  assert.match(source['workspace_boot.js'], /\/api\/schema\?/);
});
