const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

// Exercise the real editor and preview handlers with an isolated inbox.
async function editor(direct=null,channel='instagram',account=undefined) {
  const nodes=new Map(), listeners={}, requests=[], notices=[];
  function node(id) {
    if(id==='brand-instagram-link'||id==='brand-instagram-note')return null;
    if(!nodes.has(id)) nodes.set(id,{id, value:'', innerHTML:'', open:false, checked:false,
      showModal(){this.open=true;},close(){this.open=false;},addEventListener(){},
      querySelector(){return null;},insertAdjacentHTML(){},closest(){return null;}});
    return nodes.get(id);
  }
  function on(event,fn){(listeners[event]??=[]).push(fn);}
  const emit=(event,target)=>Promise.all(listeners[event].map(fn=>fn({target})));
  const edit=value=>{node('brand-draft').value=value;return emit('input',node('brand-draft'));};
  const action=brand=>emit('click',{closest:selector=>selector==='[data-brand]'?{dataset:{brand}}:null});
  const voice={enabled:true,version:1,count:0,total:0,traits:[],examples:[],direct};
  let draft=null;
  const env=vm.createContext({
    document:{addEventListener:on,body:node('body'),getElementById:node,querySelector:node,querySelectorAll:()=>[]},
    addEventListener:on,setInterval(){},clearTimeout(){},navigate(next){env.view=next;},view:'brands',
    esc:value=>String(value??''),paymentSummaryHtml:()=>'',toast:message=>notices.push(message),
    async api(path,opts){
      const data=opts?JSON.parse(opts.body):null;
      if(opts)requests.push([path,data]);
      if(path==='/api/brands/deal')return {
        deal:{id:'deal',version:1,channel,account,brand:'Example'},
        messages:[{id:'msg',analysis_status:'ready',body:'Can we collaborate?',happened_at:1000}],
        drafts:draft?[draft]:[],sent:[],media_kit:{enabled:true,version:1},reply_voice:voice};
      if(path==='/api/brands/deal/personalize')return {draft_reply:'Suggested reply',media_kit_version:1,
        personalization:{used:[],notes:['Private note']},reply_voice:{applied:false}};
      if(path==='/api/brands/deal/draft'){
        draft={...data,id:'draft',version:data.version+1,source:'edited'};
        if(env.changeWhileSaving)await edit('A newer edit');
        return draft;
      }
      if(path==='/api/brands/drafts/draft/preview')return {
        body:draft.body,channel,account,recipient:'A brand',review_token:'review'+draft.version};
      if(path==='/api/brands/send')return {status:'accepted',detail:'Accepted by Instagram.'};
      if(path.startsWith('/api/reply-voice?'))return voice;
      if(path==='/api/reply-voice/direct'){
        voice.direct={...direct,offered:false,enabled:data.enabled};
        voice.version++;
        return {...voice};
      }
      throw Error('Unexpected request '+path);
    }
  });
  env.window=env;
  vm.runInContext(readFileSync(join(__dirname,'../replylane/static/brands.js'),'utf8'),env);
  vm.runInContext(readFileSync(join(__dirname,'../replylane/static/deal-workspace.js'),'utf8'),env);
  await env.brandOpenDeal('deal');
  return {node,requests,notices,action,edit,env};
}

test('Preview saves the latest edit, cancellation sends nothing and only the new preview can send',async()=>{
  const {node,requests,action,edit}=await editor();
  assert.match(node('view-brand-detail').innerHTML,/Preview reply.*Save for later/);
  assert.match(node('brand-voice-note').innerHTML,/Learns automatically/);
  await action('personalize');
  assert.doesNotMatch(node('brand-kit-note').innerHTML,/save your draft/i);
  await edit('First version');
  await action('preview');
  assert.equal(node('brand-preview-dialog').open,true);
  assert.match(node('brand-preview-content').innerHTML,/First version/);
  await action('cancel-preview');
  await action('send');
  assert.equal(requests.some(([url])=>url.endsWith('/send')),false);
  await edit('Approved final reply');
  await action('preview');
  assert.match(node('brand-preview-content').innerHTML,/Approved final reply/);
  await action('send');
  assert.deepEqual(requests.map(([url])=>url.split('/').at(-1)),['personalize','draft','preview','draft','preview','send']);
  assert.equal(requests.at(-1)[1].review_token,'review2');
  assert.equal(requests.at(-1)[1].confirmed,true);
});

test('Save for later never teaches a style and sending needs no manual learning step',async()=>{
  const {requests,notices,node,action,edit}=await editor();
  await edit('An unfinished reply');
  await action('save-draft');
  await action('voice-manage');
  assert.deepEqual(requests.map(([url])=>url),['/api/brands/deal/draft']);
  assert.match(notices.at(-1),/Nothing was sent/);
  assert.match(node('brand-voice-content').innerHTML,/Pause learning/);
  assert.doesNotMatch(node('brand-voice-content').innerHTML,/voice-learn/);
  assert.doesNotMatch(node('brand-voice-content').innerHTML,/voice-history/);
});

test('Manage style explains automatic history without making a write or changing the editor',async()=>{
  const {action,edit,node,requests}=await editor();
  await edit('Still composing this reply');
  await action('voice-manage');
  assert.match(node('brand-voice-content').innerHTML,/automatically learns from past and new replies/);
  assert.deepEqual(requests,[]);
  assert.doesNotMatch(node('brand-voice-content').innerHTML,/voice-history/);
  assert.equal(node('brand-draft').value,'Still composing this reply');
});

test('Typing during a save preserves the new text and stops the stale preview',async()=>{
  const {env,requests,node,action,edit}=await editor();
  await edit('Older edit');
  env.changeWhileSaving=true;
  await action('preview');
  assert.equal(node('brand-draft').value,'A newer edit');
  assert.equal(node('brand-preview-dialog').open,false);
  assert.equal(requests.length,1);
  assert.match(node('brand-error').textContent,/reply changed/);
});

for(const channel of ['instagram','email']){
  test('Direct '+channel+' learning is optional in the editor and never sends',async()=>{
    const name=channel==='email'?'Gmail':'Instagram';
    const {action,node,edit,requests,env}=await editor({account:'creator',key:'account-key',offered:true,enabled:false},channel);
    const note=node('brand-voice-note');
    assert.ok(note.innerHTML.includes('Include replies sent in '+name+'?'));
    assert.match(note.innerHTML,/creator.*30 days.*Allow style learning.*Not now/s);
    assert.deepEqual(requests,[]);
    await edit('Unfinished');
    await action('direct-allow');
    assert.deepEqual(requests,[['/api/reply-voice/direct',{channel,key:'account-key',version:1,enabled:true,confirmed:true}]]);
    assert.match(note.innerHTML,/Learns from replies sent here and directly/);
    assert.doesNotMatch(note.innerHTML,/direct-allow/);
    await action('voice-manage');
    assert.match(node('brand-voice-content').innerHTML,/Stop and clear/);
    env.confirm=()=>true;
    await action('direct-stop');
    assert.equal(requests.length,2);
    assert.equal(requests[1][1].enabled,false);
    assert.equal(node('brand-draft').value,'Unfinished');
  });
}
test('Not now hides the prompt until the creator visits Manage style',async()=>{
  const {action,node,requests}=await editor({account:'creator',key:'account-key',offered:true,enabled:false});
  await action('direct-skip');
  assert.equal(requests[0][1].confirmed,false);
  assert.doesNotMatch(node('brand-voice-note').innerHTML,/direct-allow/);
  await action('voice-manage');
  assert.match(node('brand-voice-content').innerHTML,/Allow style learning/);
});

test('Email shows the receiving mailbox in the conversation, consent and final preview',async()=>{
  const account='second@example.com';
  const {action,node,edit,requests}=await editor({account,key:'second',offered:true,enabled:false},'email',account);
  assert.match(node('view-brand-detail').innerHTML,/Received by second@example.com/);
  await action('direct-allow');
  assert.equal(requests[0][1].account,account);
  await edit('Hi, thanks for sharing the brief with me.');
  await action('preview');
  assert.match(node('brand-preview-content').innerHTML,/From:<\/strong> second@example.com/);
  assert.ok(requests.every(([path])=>path!=='/api/brands/send'));
});
