/* The dashboard's AI support chat (workspace_ai.js): the reply renderer builds
 * DOM nodes from the model's text (never HTML), and the page facts it sends. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

import { FakeDocument } from './fake_dom.mjs';

const ASSETS = new URL('../../src/alhazen/cli/assets/', import.meta.url);

function load({ search = '', crumb = '', errorText = '', hidden = true } = {}) {
  const document = new FakeDocument();
  const breadcrumb = document.createElement('span');
  breadcrumb.id = 'breadcrumb';
  breadcrumb.textContent = crumb;
  const error = document.createElement('div');
  error.id = 'error';
  error.textContent = errorText;
  error.hidden = hidden;
  const byId = { breadcrumb, error };
  document.getElementById = (id) => byId[id] || null;
  const context = vm.createContext({
    window: {},
    document,
    location: { search },
    URLSearchParams,
  });
  vm.runInContext(readFileSync(new URL('workspace_ai.js', ASSETS), 'utf8'), context);
  return context.window.WorkspaceAI;
}

test('a reply is drawn as paragraphs, lists and code blocks from text', () => {
  const ai = load();
  const node = ai._renderReply('# Run it\nUse the Run page.\nThen press Start.\n\n- first\n- second\n\n```\nuv run alhazen dashboard --project .\n```\n1. one\n2) two');
  const kinds = node.children.map((c) => c.tagName.toLowerCase() + (c.className ? '.' + c.className : ''));
  assert.deepEqual(kinds, ['p.ai-heading', 'p', 'ul', 'pre', 'ol']);
  assert.equal(node.children[0].textContent, 'Run it');
  assert.equal(node.children[1].textContent, 'Use the Run page. Then press Start.');
  assert.deepEqual(node.children[2].children.map((li) => li.textContent), ['first', 'second']);
  assert.equal(node.children[3].textContent, 'uv run alhazen dashboard --project .');
  assert.deepEqual(node.children[4].children.map((li) => li.textContent), ['one', 'two']);
});

test('model output is text, never markup', () => {
  const ai = load();
  const node = ai._renderReply('<script>alert(1)</script> and <b>bold</b>');
  assert.equal(node.children.length, 1);
  assert.equal(node.children[0].textContent, '<script>alert(1)</script> and <b>bold</b>');
  // Only the inline marks make elements (span, strong, code); nothing from the text does.
  assert.deepEqual(node.children[0].children.map((c) => c.tagName.toLowerCase()), ['span']);
  const marked = ai._renderReply('Use **Run** and `--rig lab`.');
  assert.deepEqual(marked.children[0].children.map((c) => c.tagName.toLowerCase()), ['span', 'strong', 'span', 'code', 'span']);
  assert.equal(marked.children[0].textContent, 'Use Run and --rig lab.');
});

test('the page facts name the view, the open experiment and a shown error', () => {
  // The facts come from the script's own realm (vm), so they are compared by value.
  const facts = (ai) => JSON.parse(JSON.stringify(ai._context()));
  const plain = load({ search: '?view=rigs' });
  assert.deepEqual(facts(plain), { page: 'rigs', surface: 'dashboard' });
  const open = load({ search: '?project=p1&view=run', crumb: 'Dots', errorText: 'Rig file missing', hidden: false });
  assert.deepEqual(facts(open), { page: 'run', surface: 'dashboard', experiment: 'Dots', lastError: 'Rig file missing' });
  const quiet = load({ search: '?project=p1&view=data', crumb: 'Dots', errorText: 'old', hidden: true });
  assert.equal(quiet._context().lastError, undefined);
});
