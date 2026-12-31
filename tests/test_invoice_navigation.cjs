const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');
const {randomUUID} = require('node:crypto');

// Exercise the invoice module's own navigation, draft state and review guards.
function workspace() {
  const nodes = new Map(), listeners = {}, prompts = [], writes = [];
  const on = (name, callback) => (listeners[name] ??= []).push(callback);
  const emit = (name, event) => Promise.all(listeners[name].map(fn => fn(event)));
  function el(id) {
    if (!nodes.has(id)) nodes.set(id, {id, dataset: {}, innerHTML:'', checked:false,
      addEventListener(){}, classList:{toggle(){},remove(){}}, scrollIntoView(){},
      replaceChildren(){this.innerHTML='';}, querySelectorAll(){return [];}});
    return nodes.get(id);
  }
  const legal = {dataset:{profile:'legal_name'}, value:'First Studio'};
  el('inv-profile-form').querySelectorAll = () => [legal];
  let profile = {legal_name:legal.value, version:1, missing:['bank_name'], series:[]};
  let pending;
  const env = vm.createContext({
    document:{addEventListener:on, getElementById:el, querySelectorAll:()=>[]},
    addEventListener:on, view:'', state:{mode:'sandbox'}, crypto:{randomUUID},
    esc:x=>String(x??''), icon:()=>'', toast(){}, confirm(msg){prompts.push(msg);return env.discard;},
    async api(url, options) {
      if (url==='/api/invoices') return {invoices:[]};
      assert.equal(url,'/api/invoices/profile');
      if (options) {
        writes.push(JSON.parse(options.body));
        if (env.reject) throw Error('Please check the bank details.');
        profile={...profile,...writes.at(-1),missing:[],version:profile.version+1};
      }
      return profile;
    },
    navigate(next){
      if (!env.invoiceCanLeave(next)) return false;
      env.view=next;
      pending=emit('replylane:view',{detail:next});
      return true;
    }
  });
  env.window=env;
  for (const file of ['invoices','workspace']) vm.runInContext(
    readFileSync(join(__dirname,'../replylane/static/'+file+'.js'),'utf8'),env);
  async function action(inv, index) {
    const button={dataset:{inv,index}};
    await emit('click',{target:{closest:selector=>selector==='[data-inv]'?button:null}});
    await pending;
  }
  const input=(field,value)=>emit('input',{target:{id:field,value,dataset:{invField:field},
    closest:selector=>selector===(field==='legal_name'?'#inv-profile-form':'#inv-editor-form')}});
  async function billingName(name){legal.value=name;await input('legal_name',name);}
  return {el,env,action,input,billingName,prompts,writes,async go(next){env.navigate(next);await pending;}};
}

test('Billing details lives beside New invoice and returns to the ledger',async()=>{
  const {go,action,el,env}=workspace();
  await go('settings');
  assert.doesNotMatch(el('view-settings').innerHTML,/Billing details|invoice-profile/);
  assert.match(el('view-settings').innerHTML,/Connected accounts.*Reminders/s);
  await go('invoices');
  assert.match(el('view-invoices').innerHTML,/Billing details.*New invoice/);
  assert.doesNotMatch(el('inv-list').innerHTML,/data-inv="profile"/);
  await action('profile');
  assert.match(el('view-invoice-profile').innerHTML,/Invoices.*Billing details.*Back to invoices/);
  await action('save-profile');
  assert.equal(env.view,'invoices');
});

test('billing edits keep multiple unsaved drafts and refresh the active review',async()=>{
  const {action,go,input,billingName,el,env,prompts,writes}=workspace();
  await go('invoices');
  await action('new');await action('entry-manual');
  await input('client_name','First client');
  await action('add-draft');await input('client_name','Second client');
  await action('review-invoice');
  el('inv-reviewed').checked=true;
  await action('profile');
  assert.match(el('view-invoice-profile').innerHTML,/Back to review/);
  await billingName('Updated Studio');await action('save-profile');
  assert.equal(env.view,'invoice-editor');
  assert.equal(prompts.length,0);
  assert.equal(writes.length,1);
  assert.equal(writes[0].version,1);
  assert.match(el('inv-paper').innerHTML,/Updated Studio.*Second client/s);
  assert.equal(el('inv-billing-notice').innerHTML,'');
  assert.equal(el('inv-reviewed').checked,false);
  await action('issue');
  assert.match(el('inv-error').textContent,/review confirmation/);
  await action('edit-details');await action('tab',0);
  assert.match(el('inv-paper').innerHTML,/Updated Studio.*First client/s);
  assert.equal(env.invoiceCanLeave('home'),false);
});

test('returning without saving billing edits never discards the invoice',async()=>{
  const {go,action,input,billingName,env,prompts,el,writes}=workspace();
  await go('invoices');await action('new');await action('entry-manual');
  await input('client_name','Keep this client');await action('profile');
  await billingName('Unsaved name');await action('resume-invoice');
  assert.equal(env.view,'invoice-profile');
  assert.match(prompts[0],/billing details/);
  assert.equal(env.invoiceCanLeave('settings'),false);
  assert.match(prompts.at(-1),/billing details and invoice changes/);
  env.discard=true;await action('resume-invoice');env.discard=false;
  assert.equal(env.view,'invoice-editor');
  assert.match(el('inv-paper').innerHTML,/First Studio.*Keep this client/s);
  assert.equal(env.invoiceCanLeave('invoices'),false);
  assert.equal(writes.length,0);
});

test('failed profile save stays on the form and can be retried',async()=>{
  const {go,action,input,billingName,env,el}=workspace();
  await go('invoices');await action('new');await action('entry-manual');
  await input('client_name','Private client');await action('profile');
  await billingName('Revised Studio');env.reject=true;await action('save-profile');
  assert.equal(env.view,'invoice-profile');
  assert.match(el('inv-profile-error').textContent,/bank details/);
  env.reject=false;await action('save-profile');
  assert.equal(env.view,'invoice-editor');
  assert.match(el('inv-paper').innerHTML,/Revised Studio.*Private client/s);
});
