import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import vm from 'node:vm';

export async function runDemoUiTests() {
  const source = await readFile(new URL('../replylane/static/demo.js', import.meta.url), 'utf8');
  class Element {
    constructor() { this.listeners = {}; this.value = ''; this.textContent = ''; this.disabled = false; this.checked = false; this.children = []; }
    addEventListener(name, callback) { this.listeners[name] = callback; }
    replaceChildren(...children) { this.children = children; this.value = ''; }
    append(child) { this.children.push(child); }
    showModal() { this.open = true; }
    close() { this.open = false; }
  }
  const fields = Object.fromEntries(['username','media_id','keywords','message','link','public_reply_enabled','public_reply_options'].map(name => [name,new Element()]));
  const nodes = Object.fromEntries(['demo-dialog','demo-form','demo-status','demo-error','demo-toggle','demo-refresh','demo-close'].map(name => [name,new Element()]));
  const document = new Element();
  document.getElementById = name => nodes[name];
  const form = nodes['demo-form'];
  form.elements = {namedItem: name => fields[name]};
  form.querySelectorAll = () => [nodes['demo-toggle'], nodes['demo-refresh'], nodes['demo-close']];
  const initial = {enabled:false, identity_verified:false, status:'not_configured', username:'', media_id:'',
    revision:'revision-one', keywords:[], message:'', link:'', public_reply_enabled:false, public_reply_options:[],
    posts:[{id:'3000001',caption:'<script>synthetic caption</script>'}]};
  let response = structuredClone(initial), fail = false;
  const calls = [];
  const api = async (path, options={}) => {
    calls.push({path, options});
    if (fail) throw new Error('Synthetic stale revision');
    return structuredClone(response);
  };
  vm.runInNewContext(source, {document, api, Option: class {constructor(text, value) { this.text = text; this.value = value; }}});
  const flush = async () => { for (let i=0;i<6;i++) await Promise.resolve(); };
  const open = () => document.listeners.click({target:{closest: () => ({})}});
  open(); await flush();
  assert.equal(nodes['demo-toggle'].disabled, true);
  assert.equal(fields.media_id.children[1].text, '<script>synthetic caption</script>');
  nodes['demo-toggle'].listeners.click(); await flush();
  assert.equal(calls.length, 1, 'Unverified setup must not request enable');

  fields.username.value = 'synthetic_private_person';
  fields.media_id.value = '3000001'; fields.keywords.value = 'demo, test';
  fields.message.value = 'Synthetic reply';
  form.listeners.submit({preventDefault(){}}); await flush();
  const submitted = JSON.parse(calls.at(-1).options.body);
  assert.equal(submitted.username, 'synthetic_private_person');
  assert.deepEqual(Array.from(submitted.keywords), ['demo','test']);
  assert.equal(submitted.enabled, undefined);
  assert.equal(submitted.sender_id, undefined);

  response = {...initial, username:'synthetic_private_person', identity_verified:true, status:'verified'};
  nodes['demo-refresh'].listeners.click(); await flush();
  assert.equal(nodes['demo-toggle'].disabled, false);
  assert.equal(calls.at(-1).path, '/api/demo', 'Checking verification never enables automatically');
  fields.username.value = 'different_synthetic_person'; form.listeners.input();
  nodes['demo-toggle'].listeners.click(); await flush();
  assert.equal(calls.at(-1).path, '/api/demo', 'Editing verified settings requires saving again');

  open(); await flush();
  nodes['demo-toggle'].listeners.click(); await flush();
  assert.deepEqual(JSON.parse(calls.at(-1).options.body), {enabled:true, revision:'revision-one'});
  response = {...response, enabled:true, status:'enabled', revision:'revision-two'};
  open(); await flush();
  fields.username.value = 'unsaved_change'; form.listeners.input();
  nodes['demo-toggle'].listeners.click(); await flush();
  assert.deepEqual(JSON.parse(calls.at(-1).options.body), {enabled:false, revision:'revision-two'});

  fail = true;
  open();
  assert.equal(fields.username.value, '', 'Opening must clear the previous workspace identity before awaiting the server');
  await flush();
  assert.equal(nodes['demo-toggle'].disabled, true);
  assert.equal(nodes['demo-error'].textContent, 'Synthetic stale revision');
  return {checks: 7, status: 'passed'};
}
