/* workspace_problem.js: a validation error as pydantic prints it, read into
 * what the page shows. Nothing of the raw text may reach the summary. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const ASSETS = new URL('../../src/alhazen/cli/assets/', import.meta.url);
const context = vm.createContext({});
vm.runInContext(`${readFileSync(new URL('workspace_problem.js', ASSETS), 'utf8')}\nglobalThis.Problem = Problem;`, context);
const P = context.Problem;

const RAW = `invalid config in /somewhere/configs/booth/rig-booth.yaml:
3 validation errors for RigConfig
monitor.height_px
  Field required [type=missing, input_value={'width_px': -5}, input_type=dict]
    For further information visit https://errors.pydantic.dev/2.13/v/missing
monitor.width_px
  Input should be greater than 0 [type=greater_than, input_value=-5, input_type=int]
    For further information visit https://errors.pydantic.dev/2.13/v/greater_than
devices.reward.channel
  Value error, channel must be one of dout0, dout1. [type=value_error, input_value='x', input_type=str]
    For further information visit https://errors.pydantic.dev/2.13/v/value_error`;

test('each setting is read with its path and its fault in plain words', () => {
  const p = P.read(RAW);
  assert.equal(p.count, 3);
  assert.deepEqual(JSON.parse(JSON.stringify(p.items)), [
    {path: 'monitor.height_px', words: 'missing'},
    {path: 'monitor.width_px', words: 'should be greater than 0'},
    {path: 'devices.reward.channel', words: 'channel must be one of dout0, dout1'},
  ]);
  assert.equal(p.raw, RAW);
});

test('text that is not a validation error is left alone', () => {
  assert.equal(P.read('The folder is not there.'), null);
  assert.equal(P.read(null), null);
  assert.equal(P.line('The folder is not there.\nsecond line'), 'The folder is not there.');
  assert.equal(P.html('a < b'), '<span class="wrapany">a &lt; b</span>');
});

test('the one line names the subject and the count, singular and plural', () => {
  assert.equal(P.line(RAW, 'Rig config booth'), 'Rig config booth does not load: 3 settings are missing or invalid');
  assert.equal(P.line('1 validation error for RigConfig\ndata_root\n  Field required [type=missing, input_value={}, input_type=dict]'), '1 setting is missing or invalid');
  assert.equal(P.line(`booth does not load, so it cannot be measured: ${RAW}`), 'booth does not load, so it cannot be measured: 3 settings are missing or invalid');
});

test('the summary shows no input value and no address; the full text is behind the disclosure with Copy', () => {
  const html = P.html(RAW, {subject: 'Rig config booth', label: (p) => (p === 'monitor.height_px' ? 'Display > Height' : ''), key: (p) => `<button data-path="${p}">Edit</button>`});
  const shown = html.slice(0, html.indexOf('<details'));
  assert.ok(!/input_value|errors\.pydantic\.dev|\[type=/.test(shown));
  assert.match(shown, /Display &gt; Height: missing/);
  assert.match(shown, /<span class="mono">monitor\.width_px<\/span>: should be greater than 0/);
  assert.equal((shown.match(/>Edit</g) || []).length, 3);
  const hidden = html.slice(html.indexOf('<details'));
  assert.match(hidden, /<summary>Show the full error<\/summary>/);
  assert.match(hidden, /errors\.pydantic\.dev/);
  const id = /<pre[^>]* id="([^"]+)"/.exec(hidden)[1];
  assert.ok(hidden.includes(`data-act="copy-from" data-from="${id}"`));
});

test('a traceback before the list stays in the full error', () => {
  /* Update config with a required number emptied: the check runs in the experiment's interpreter and its stderr is the answer. */
  const text = ['Invalid task settings for configs/task.yaml:', 'Traceback (most recent call last):', '  File "C:\exp\workspace_schema.py", line 171, in main', '    cls.params_model.model_validate(json.load(sys.stdin))', '           ^^^^^^^^^^^', 'pydantic_core._pydantic_core.ValidationError: 1 validation error for TaskParams', 'paradigm.n_per_condition', '  Input should be a valid integer [type=int_type, input_value=None, input_type=NoneType]'].join('\n');
  assert.equal(P.line(text), 'Invalid task settings for configs/task.yaml: 1 setting is missing or invalid');
  const html = P.html(text), shown = html.slice(0, html.indexOf('<details'));
  assert.doesNotMatch(shown, /Traceback|model_validate|pydantic_core/);
  assert.match(shown, /paradigm\.n_per_condition<\/span>: not a whole number/);
  assert.ok(html.slice(html.indexOf('<details')).includes('Traceback (most recent call last):'));
});
