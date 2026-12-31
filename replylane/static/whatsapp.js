/* WhatsApp setup is private to the workspace. This feature receives, never sends. */
(() => {
  const q = id => document.getElementById(id);
  const states = {not_connected:'Not connected',needs_webhook:'Finish webhook setup',needs_subscription:'Enable incoming messages',waiting_for_message:'Waiting for the first message',receiving:'Receiving enquiries'};
  let setup = null, busy = false, dirty = false;
  const action = (name,label,disabled=false) => `<button type="button" class="button secondary" data-wa="${name}" ${disabled?'disabled':''}>${label}</button>`;
  const post = (path,data) => api('/api/brands/whatsapp/'+path,{method:'POST',body:JSON.stringify(data)});
  window.whatsappStateLabel = state => states[state] || 'Needs connection';
  window.whatsappCanLeave = () => {
    if(busy){toast('Wait for WhatsApp setup to finish.');return false;}
    if(dirty&&!confirm('Leave without saving your WhatsApp setup?'))return false;
    dirty=false;return true;
  };
  window.whatsappConnectionCard = c => `<section class="brand-panel"><div class="brand-connect-icon">◉</div><h2>WhatsApp</h2><strong>${esc(c.account||'Connect your business number')}</strong><p>Capture new enquiries and prepare replies using your media kit. Review and copy your draft to reply from your WhatsApp inbox.</p><p class="brand-muted">${esc(states[c.state]||'Not connected')}${c.last_received?' · Last captured '+esc(new Date(c.last_received*1000).toLocaleString()):''}</p><div class="brand-actions">${action('setup',c.configured?'Manage WhatsApp':'Set up WhatsApp')}</div></section>`;
  window.whatsappSetupShell = () => '<details id="whatsapp-setup" class="brand-panel brand-oauth-setup"><summary>WhatsApp connection setup</summary><div id="whatsapp-setup-content"><p>Connect a number registered with the WhatsApp Business Platform. A personal WhatsApp account cannot connect directly.</p>'+action('load','Open setup')+'</div></details>';

  async function load(){setup=await api('/api/brands/whatsapp');render();}
  function render(){
    const c=setup;
    const card=document.querySelector('[data-wa="setup"]')?.closest('section');
    if(card)card.outerHTML=window.whatsappConnectionCard(c);
    q('whatsapp-setup-content').innerHTML=`
      <p>Use a number registered with the WhatsApp Business Platform. Installing the WhatsApp Business app alone does not connect it to JustCreate. An existing Business app number needs Meta’s supported coexistence onboarding before this setup.</p>
      <p class="brand-muted">New messages only. Attachments are listed for manual review. Replies are drafted here and sent from your WhatsApp inbox.</p>
      <p><a href="https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started" target="_blank" rel="noopener noreferrer">Meta setup guide</a> · <a href="https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-business-app-users" target="_blank" rel="noopener noreferrer">Using an existing Business app number</a></p>
      ${!c.live?'<div class="brand-note">This is a sandbox. Use the live workspace to connect a real WhatsApp number.</div>':''}
      <p role="status"><strong>${esc(states[c.state])}</strong>${c.account?' · '+esc(c.account):''}</p>
      <p id="whatsapp-error" class="form-error" role="alert"></p>
      <h3>1. Connect your registered number</h3>
      <form id="whatsapp-form" class="whatsapp-form">
        <div class="brand-fields"><div><label for="wa-app">Meta app ID</label><input id="wa-app" name="app_id" value="${esc(c.app_id)}" inputmode="numeric" pattern="[0-9]{3,40}" maxlength="40" required></div>
        <div><label for="wa-account">WhatsApp account ID</label><input id="wa-account" name="waba_id" value="${esc(c.waba_id)}" inputmode="numeric" pattern="[0-9]{3,40}" maxlength="40" required><small class="brand-muted">The WABA ID or Messaging account ID shown in Meta’s API setup.</small></div></div>
        <label for="wa-phone">Phone number ID</label><input id="wa-phone" name="phone_id" value="${esc(c.phone_id)}" inputmode="numeric" pattern="[0-9]{3,40}" maxlength="40" required><small class="brand-muted">Use Meta’s numeric ID, not the phone number itself.</small>
        <label for="wa-secret">Meta app secret</label><input id="wa-secret" name="app_secret" type="password" maxlength="32" autocomplete="new-password" ${c.can_reuse_meta_secret||c.configured?'':'required'}><small class="brand-muted">${c.can_reuse_meta_secret||c.configured?'Leave blank to reuse the saved secret for the same Meta app. Enter the matching secret if you choose a different app.':'Find this in your Meta app’s basic settings.'}</small>
        <label for="wa-token">WhatsApp access token</label><input id="wa-token" name="access_token" type="password" maxlength="4096" autocomplete="new-password" required><small class="brand-muted">Use a system user token for this app with whatsapp_business_messaging and whatsapp_business_management permissions. Credentials are saved encrypted and never shown again. Do not paste secrets into chat.</small>
        <div class="brand-actions"><button class="button primary" type="submit" ${c.live?'':'disabled'}>Verify and save number</button></div>
      </form>
      ${c.configured?`<section class="whatsapp-webhook"><h3>2. Verify the callback in Meta</h3><p>In this Meta app, open WhatsApp, Configuration. Enter the callback URL and verify token below, then subscribe to the <strong>messages</strong> field.</p><label for="wa-callback">Callback URL</label><input id="wa-callback" readonly value="${esc(c.callback)}">${action('copy-url','Copy callback URL')}<label for="wa-verify">Verify token</label><input id="wa-verify" readonly type="password" value="${esc(c.verify_token)}">${action('copy-token','Copy verify token')}<p class="brand-muted">${c.webhook_verified?'Callback verified.':'Waiting for Meta to verify this callback.'} If the app’s public address changes, update this callback in Meta.</p><p><a href="https://developers.facebook.com/apps/" target="_blank" rel="noopener noreferrer">Open Meta apps</a></p><h3>3. Enable incoming messages</h3><p>After subscribing to the messages field in Meta, enable capture here. A new message to your business number will confirm delivery.</p><div class="brand-actions">${action('refresh','Refresh connection')}${action('subscribe',c.subscribed?'Renew subscription':'Enable incoming messages',!c.webhook_verified||!c.live)}${action('disconnect','Disconnect WhatsApp')}</div><p class="brand-muted">Disconnecting stops capture in JustCreate and removes saved WhatsApp credentials. Existing enquiries and drafts remain. The Meta app subscription is retained for any other tools using it.</p></section>`:''}`;
  }
  function controls(value){busy=value;q('whatsapp-setup-content')?.querySelectorAll('button,input').forEach(el=>el.disabled=value);if(!value&&setup){q('whatsapp-form')?.querySelector('button[type="submit"]').toggleAttribute('disabled',!setup.live);document.querySelector('[data-wa="subscribe"]')?.toggleAttribute('disabled',!setup.webhook_verified||!setup.live);}}
  function fail(error){toast(error.message,true);if(q('whatsapp-error'))q('whatsapp-error').textContent=error.message;}
  document.addEventListener('click',async e=>{
    const b=e.target.closest('[data-wa]');if(!b||busy)return;
    const kind=b.dataset.wa;
    try{
      if(kind==='setup'||kind==='load'){if(dirty)return;q('whatsapp-setup').open=true;await load();q('whatsapp-setup').scrollIntoView({behavior:'smooth',block:'start'});return;}
      if(kind==='copy-url'||kind==='copy-token'){await navigator.clipboard.writeText(kind==='copy-url'?setup.callback:setup.verify_token);toast(kind==='copy-url'?'Callback URL copied.':'Verify token copied.');return;}
      if(dirty&&!confirm('Discard unsaved WhatsApp setup changes?'))return;
      if(kind==='disconnect'&&!confirm('Stop WhatsApp capture and remove saved credentials? Enquiries and drafts will stay.'))return;
      controls(true);
      if(kind==='subscribe')await post('subscribe',{version:setup.version});
      if(kind==='disconnect')await post('disconnect',{version:setup.version});
      dirty=false;await load();
      toast(kind==='subscribe'?'Subscription enabled. Waiting for a new incoming message.':kind==='disconnect'?'WhatsApp disconnected.':'Connection refreshed.');
    }catch(error){fail(error);}finally{controls(false);}
  });
  document.addEventListener('submit',async e=>{
    if(e.target.id!=='whatsapp-form')return;e.preventDefault();if(busy)return;
    const payload={...Object.fromEntries(new FormData(e.target)),version:setup.version};
    Object.keys(payload).forEach(k=>{if(typeof payload[k]==='string')payload[k]=payload[k].trim();});
    try{controls(true);setup=await post('configure',payload);dirty=false;render();toast('Number verified. Finish the callback setup below.');}
    catch(error){fail(error);}finally{controls(false);}
  });
  document.addEventListener('input',e=>{if(e.target.closest('#whatsapp-form'))dirty=true;});
  window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue='';}});
})();
