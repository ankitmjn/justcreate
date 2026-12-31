/* A saved creator kit supplies public facts and private reply preferences. */
(() => {
  const el = id => document.getElementById(id);
  const labels = {name:'Creator name',headline:'Short introduction',location:'Current city',languages:'Languages',categories:'Content specialties',contact_email:'Public contact email',website:'Portfolio or website',terms:'Public collaboration terms'};
  let kit=null, formats={}, legacyFormats={}, dirty=false, busy=false, sample='', sampleReply=null;
  let introTimer=null, introBusy=false, introRevision=0, introAutoValue=null, introMessage='';
  const action=(name,label,extra='')=>`<button type="button" class="button secondary" data-kit="${name}" ${extra}>${label}</button>`;
  const options=(items,value)=>Object.entries(items).map(([key,label])=>`<option value="${esc(key)}" ${value===key?'selected':''}>${esc(label)}</option>`).join('');
  const formatOptions=value=>options(formats[value]?formats:{...formats,[value]:(legacyFormats[value]||value)+(value==='instagram_reel'?', choose type':', saved rate')},value);
  const field=(key,value,limit,area=false,extra='')=>`<label for="kit-${key}">${labels[key]||key}</label>${area?`<textarea id="kit-${key}" name="${key}" rows="3" maxlength="${limit}" ${extra}>${esc(value||'')}</textarea>`:`<input id="kit-${key}" name="${key}" maxlength="${limit}" value="${esc(value||'')}" ${extra}>`}`;
  const check=(name,label,checked)=>`<label class="kit-check"><input type="checkbox" name="${name}" ${checked?'checked':''}> <span>${label}</span></label>`;
  const value=(row,key)=>row.querySelector(`[data-field="${key}"]`).value;
  function rowField(prefix,key,label,value,type='text',extra=''){
    return `<div><label for="${prefix}-${key}">${label}</label><input id="${prefix}-${key}" data-field="${key}" type="${type}" value="${esc(value??'')}" ${extra}></div>`;
  }
  function rateRow(r,i){const prefix=`kit-rate-${i}`;return `<fieldset class="kit-row kit-rate"><legend>Rate ${i+1}</legend><label for="${prefix}-format">Content format</label><select id="${prefix}-format" data-field="format">${formatOptions(r.format)}</select><div class="brand-fields">${rowField(prefix,'quantity','Quantity included',r.quantity,'number','min="1" max="365" required')}${rowField(prefix,'amount','Starting price',r.amount,'number','min="0.01" max="999999999.99" step="0.01" required')}</div>${rowField(prefix,'notes','Inclusions or package description',r.notes,'text','maxlength="240" placeholder="For example, one revision, organic use only"')}${action('remove-rate','Remove rate',`data-index="${i}" aria-label="Remove rate ${i+1}"`)}</fieldset>`;}
  function preview(){
    if(!kit.version)return '<p class="brand-muted">Save your details to preview the kit you can download.</p>';
    const price=r=>`${kit.currency} ${Number(r.amount).toLocaleString(undefined,{maximumFractionDigits:2})}`;
    return `<p class="eyebrow">CREATOR MEDIA KIT</p><h2>${esc(kit.name)}</h2><p>${esc(kit.headline)}</p><p class="brand-muted">${esc([kit.location,kit.languages].filter(Boolean).join(' · '))}</p><p>${esc(kit.categories)}</p>${kit.show_rates&&kit.rates.length?'<h3>Commercials</h3>'+kit.rates.map(r=>`<div class="kit-preview-row"><strong>${esc(r.quantity)} × ${esc(formats[r.format]||legacyFormats[r.format]||r.format)}</strong><span>${esc(price(r))}</span><small>${esc(r.notes)}</small></div>`).join(''):''}${kit.terms?'<h3>Working together</h3><p class="kit-preserve">'+esc(kit.terms)+'</p>':''}<p>${esc(kit.contact_email)}</p>${kit.website?'<a href="'+esc(kit.website)+'" target="_blank" rel="noopener noreferrer">Portfolio or website</a>':''}`;
  }
  function render(data=kit){
    const p=data.preferences;
    el('view-media-kit').innerHTML=`<div class="brand-heading"><div><p class="eyebrow">Your studio</p><h1>Media kit</h1><p>Your introduction, rates, and terms. Ready for the next conversation.</p></div><div class="brand-actions">${action('reload','Reload saved kit')}<a class="button secondary" id="kit-download" href="/api/media-kit/pdf?version=${kit.version}" ${kit.version?'download':'aria-disabled="true"'}>Download PDF</a><button type="submit" form="media-kit-form" class="button primary">Save media kit</button></div></div><p id="kit-error" class="form-error" role="alert"></p><p id="kit-save-status" class="brand-muted" role="status">${dirty?'Unsaved changes':kit.version?'Saved '+new Date(kit.updated_at*1000).toLocaleString():'Start with your creator name. Add the details you want brands to see.'}</p>
      <div class="kit-layout"><form id="media-kit-form"><section class="brand-panel"><h2>Shareable details</h2><p class="brand-muted">These details appear in your downloadable kit.</p>${field('name',data.name,80,false,'required')}${field('categories',data.categories,200,false,'placeholder="Food, fashion, travel" aria-describedby="kit-intro-status"')}${field('headline',data.headline,140,false,'placeholder="Your intro will be generated from your specialties" aria-describedby="kit-intro-status"')}<p id="kit-intro-status" class="brand-muted" role="status">${esc(introMessage||'Add your content specialties to automatically fill this introduction. You can edit it before saving.')}</p>${action('generate-intro','Generate intro')}<div class="brand-fields"><div>${field('location',data.location,100)}</div><div>${field('languages',data.languages,150)}</div></div>${field('contact_email',data.contact_email,200,false,'type="email"')}${field('website',data.website,500,false,'type="url" placeholder="https://"')}</section>
      <section class="brand-panel"><h2>Commercials</h2><label for="kit-currency">Rate currency</label><select id="kit-currency" name="currency">${options(Object.fromEntries([...new Set([data.currency,'INR','USD','GBP','EUR','AED','CAD','AUD'])].map(c=>[c,c])),data.currency)}</select><p class="brand-muted">For low offers, drafts suggest passing if the budget is fixed or countering if it’s negotiable. Without an exact match, this applies only below half your lowest comparable rate. The counteroffer names that format and price as a reference.</p><div id="kit-rates">${data.rates.map(rateRow).join('')}</div>${action('add-rate','Add rate or package',data.rates.length>=12?'disabled':'')}${field('terms',data.terms,500,true)}${check('show_rates','Include commercials in the downloadable PDF',data.show_rates)}</section>
      <section class="brand-panel"><h2>Private reply preferences</h2><p class="brand-muted">These settings guide your reply drafts and stay out of the PDF. Existing saved replies change only when you choose to replace them.</p>${check('use_for_replies','Use my media kit for personalized draft replies',data.use_for_replies)}${check('use_billing_phone','Include my phone from Billing details when a brand asks for my number',p.use_billing_phone)}<label for="kit-tone">Reply tone</label><select id="kit-tone" name="tone">${options({warm:'Warm and friendly',concise:'Short and direct',professional:'Professional'},p.tone)}</select><fieldset class="kit-options"><legend>Open to</legend>${Object.entries({paid:'Paid campaigns',gifted:'Gifted or barter collaborations',affiliate:'Affiliate partnerships',event:'Event appearances'}).map(([k,l])=>check('accept_'+k,l,p.collaborations.includes(k))).join('')}</fieldset><label for="kit-quote">When to quote rates</label><select id="kit-quote" name="quote_rates">${options({when_asked:'When the brand asks for rates, a media kit or a counteroffer',always:'Include matching starting rates in the first reply',ask_first:'Ask for scope first, even when rates are requested'},p.quote_rates)}</select><label for="kit-usage">Usage rights</label><select id="kit-usage" name="usage">${options({ask:'Ask about usage before discussing terms',separate:'Quote usage separately from content creation',included:'Base rates include agreed usage, confirm its scope'},p.usage)}</select><label for="kit-lead">Usual production notice in days</label><input id="kit-lead" name="lead_days" type="number" min="0" max="365" value="${esc(p.lead_days)}"><label for="kit-opening">Preferred opening sentence</label><input id="kit-opening" name="opening_line" maxlength="180" value="${esc(p.opening_line)}" placeholder="Optional, replaces the default greeting"><label for="kit-private">Private review notes</label><textarea id="kit-private" name="private_notes" rows="3" maxlength="800">${esc(p.private_notes)}</textarea><p class="brand-muted">Notes are shown to you during review. They are never copied into replies or the PDF.</p><button type="submit" class="button primary">Save media kit</button></section></form>
      <aside><section class="brand-panel kit-preview"><p class="eyebrow">SAVED KIT PREVIEW</p>${preview()}</section><section class="brand-panel"><h2>Try a personalized reply</h2><p class="brand-muted">Use your saved kit with a sample enquiry. This does not create a conversation or send a message.</p><label for="kit-sample">Enquiry</label><textarea id="kit-sample" rows="5" maxlength="4000" placeholder="Could you share your commercials for one Instagram Reel and ad rights?">${esc(sample)}</textarea>${action('try-reply','Preview reply')}<div id="kit-sample-result">${sampleReply?sampleMarkup(sampleReply):''}</div></section></aside></div>`;
    setBusy(busy);
  }
  function sampleMarkup(reply){return `<p class="brand-muted">Enquiry type: ${esc(({usage:'Usage rights',rates:'Rates request',media_kit:'Media kit request',gifted:'Gifted or barter',event:'Event invitation',affiliate:'Affiliate partnership',paid:'Campaign enquiry'}[reply.personalization.enquiry_type]||'Campaign enquiry'))}</p><p class="kit-sample-reply">${esc(reply.draft_reply)}</p>${reply.personalization.notes.map(n=>`<p class="brand-muted">${esc(n)}</p>`).join('')}<p class="brand-muted">An editable suggestion. Final replies always need your review.</p>`;}
  function readForm(){
    const form=el('media-kit-form'),f=Object.fromEntries(new FormData(form));
    return {...f,version:kit.version,show_rates:form.elements.show_rates.checked,use_for_replies:form.elements.use_for_replies.checked,
      bio:kit.bio,channels:kit.channels,audience:kit.audience,highlights:kit.highlights,
      rates:[...form.querySelectorAll('.kit-rate')].map(r=>Object.fromEntries(['format','quantity','amount','notes'].map(k=>[k,value(r,k)]))),
      preferences:{use_billing_phone:form.elements.use_billing_phone.checked,tone:f.tone,quote_rates:f.quote_rates,usage:f.usage,lead_days:f.lead_days,opening_line:f.opening_line,private_notes:f.private_notes,collaborations:['paid','gifted','affiliate','event'].filter(k=>form.elements['accept_'+k].checked)}};
  }
  function setBusy(value){busy=value;el('view-media-kit').querySelectorAll('button').forEach(b=>b.disabled=value||introBusy||(b.dataset.kit==='add-rate'&&el('media-kit-form').querySelectorAll('.kit-rate').length>=12));}
  function cancelIntro(){clearTimeout(introTimer);introTimer=null;introRevision++;}
  function introStatus(message){introMessage=message;const status=el('kit-intro-status');if(status)status.textContent=message;}
  function canFillIntro(){const headline=el('kit-headline');return headline&&(!headline.value.trim()||headline.value===introAutoValue);}
  function queueIntro(){
    cancelIntro();
    if(!el('kit-categories')?.value.trim()){introStatus('Add your content specialties to automatically fill this introduction. You can edit it before saving.');return;}
    if(!canFillIntro()){introStatus('Your introduction is kept as written. Choose Generate intro to replace it.');return;}
    introStatus('Your introduction will be generated from these specialties.');
    introTimer=setTimeout(()=>{introTimer=null;generateIntro();},1000);
  }
  async function generateIntro(replace=false){
    clearTimeout(introTimer);introTimer=null;
    if(introBusy||busy||view!=='media-kit')return;
    const categories=el('kit-categories').value.trim(),previous=el('kit-headline').value;
    if(!categories){introStatus('Enter your content specialties first.');return;}
    if(!replace&&!canFillIntro())return;
    const revision=introRevision;
    introBusy=true;setBusy(busy);introStatus('Generating your introduction…');
    try{
      const result=await api('/api/media-kit/generate-intro',{method:'POST',body:JSON.stringify({categories})});
      if(revision!==introRevision||view!=='media-kit'||el('kit-categories').value.trim()!==categories||el('kit-headline').value!==previous)return;
      if(typeof result.headline!=='string'||!result.headline.trim()||result.headline.length>140)throw new Error('The introduction could not be generated. Try again or write your own.');
      el('kit-headline').value=result.headline;introAutoValue=result.headline;dirty=true;el('kit-save-status').textContent='Unsaved changes';
      introStatus('Introduction generated. Edit it if you like, then save your media kit.');
    }catch(error){if(revision===introRevision&&view==='media-kit')introStatus(error.message);}
    finally{
      introBusy=false;setBusy(busy);
      if(revision!==introRevision&&view==='media-kit'&&canFillIntro()&&el('kit-categories').value.trim())queueIntro();
    }
  }
  function fail(error){el('kit-error').textContent=error.message;toast(error.message,true);}
  async function load(){cancelIntro();introAutoValue=null;introMessage='';const result=await api('/api/media-kit');kit=result.kit;formats=result.formats;legacyFormats=result.legacy_formats||{};dirty=false;sampleReply=null;render();if(!kit.headline&&kit.categories)queueIntro();}
  window.mediaKitCanLeave=next=>{if(view!=='media-kit'||next===view)return true;if(busy||introBusy){toast('Wait for the media kit action to finish.');return false;}if(dirty&&!confirm('Leave without saving your media kit changes?'))return false;dirty=false;return true;};
  window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue='';}});
  document.addEventListener('input',e=>{if(e.target.id==='kit-sample'){sample=e.target.value;return;}if(e.target.closest('#media-kit-form')){dirty=true;el('kit-save-status').textContent='Unsaved changes';if(e.target.id==='kit-categories')queueIntro();if(e.target.id==='kit-headline'){cancelIntro();introAutoValue=null;introStatus('Your introduction is ready to edit or save. Generate intro replaces it with a new suggestion.');}}});
  document.addEventListener('change',e=>{if(e.target.closest('#media-kit-form')){dirty=true;el('kit-save-status').textContent='Unsaved changes';}});
  document.addEventListener('submit',async e=>{if(e.target.id!=='media-kit-form')return;e.preventDefault();if(busy||introBusy)return;cancelIntro();try{const data=readForm();setBusy(true);kit=(await api('/api/media-kit',{method:'PUT',body:JSON.stringify(data)})).kit;dirty=false;sampleReply=null;render();toast('Media kit saved. New draft replies will use these preferences.');}catch(error){fail(error);}finally{setBusy(false);}});
  document.addEventListener('click',async e=>{
    if(e.target.closest('#kit-download')){if(!kit?.version||dirty||busy||introBusy){e.preventDefault();toast('Save your media kit before downloading the PDF.',true);}return;}
    const target=e.target.closest('[data-kit]');if(!target||busy||introBusy)return;const action=target.dataset.kit;
    try{
      if(action==='generate-intro'){await generateIntro(true);return;}
      if(['add-rate','remove-rate'].includes(action)){const data=readForm();if(action==='remove-rate')data.rates.splice(Number(target.dataset.index),1);else data.rates.push({format:formats.instagram_collab_reel?'instagram_collab_reel':'instagram_reel',quantity:1,amount:'',notes:''});dirty=true;render(data);return;}
      if(action==='reload'){if(dirty&&!confirm('Reload and discard unsaved media kit changes?'))return;setBusy(true);await load();}
      if(action==='try-reply'){if(dirty)throw new Error('Save your changes before previewing a reply.');setBusy(true);sampleReply=await api('/api/media-kit/preview-reply',{method:'POST',body:JSON.stringify({message:sample,version:kit.version})});el('kit-sample-result').innerHTML=sampleMarkup(sampleReply);}
    }catch(error){fail(error);}finally{setBusy(false);}
  });
  window.addEventListener('replylane:view',async e=>{if(e.detail!=='media-kit')return;el('breadcrumb-current').textContent='Media kit';try{if(!kit||!dirty)await load();}catch(error){el('view-media-kit').innerHTML='<p class="form-error">'+esc(error.message)+'</p>';}});
})();
