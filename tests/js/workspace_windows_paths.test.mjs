/* A file on a Windows machine is named by its name, as on any other: the folders before it are divided by backslashes there. */
import test from 'node:test';
import assert from 'node:assert/strict';
import {loadWorkspace, answersFrom, fixture} from './load_workspace.mjs';

const text = (html) => html.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
const FILE = ['C:', 'Users', 'someone', 'state', 'machine-rig', 'configs', 'mac', 'rig-mac.yaml'].join(String.fromCharCode(92));

async function windows() {
  const fx = fixture('current'), rig = fx.rig_configs.configs[0];
  rig.file = FILE;
  const page = await loadWorkspace({hash: '#/settings/rigs', answer: answersFrom(fx)});
  return {page, rig};
}

test('the rig editor says the file\'s name, not the folders it is in', async () => {
  const {page, rig} = await windows();
  await page.open('rig-settings', rig.name);
  const said = text(page.document.getElementById('u5dialog').innerHTML);
  assert.ok(said.includes('as rig-mac.yaml .'), said.slice(0, 300));
  assert.ok(!said.includes('someone'), said.slice(0, 300));
});

test('the rig file as text is headed by the file\'s name', async () => {
  const {page, rig} = await windows();
  await page.open('rig-file', rig.name);
  const d = page.document.getElementById('u5dialog');
  assert.ok(!text(d.innerHTML).includes('someone'), text(d.innerHTML).slice(0, 300));
  assert.ok(text(d.innerHTML).includes('rig-mac.yaml'));
});
