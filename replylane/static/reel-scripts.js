/* A reviewed brief and immutable Reel versions inside the existing deal. */
(() => {
  const q=id=>document.getElementById(id), root=()=>q('view-reel-script');
  const clone=value=>JSON.parse(JSON.stringify(value));
  let selected='',record=null,draft=null,briefDirty=false,draftDirty=false,busy=false,epoch=0,preview=null,oldVersion=null;
  let revisionFeedback='',keptPassages='';
  let concepts=[],shotsOpen=false,pendingRevision=null,pendingExtraction=null;
  try{selected=sessionStorage.getItem('justcreate.currentDeal')||'';}catch{}
  const button=(action,label,extra='')=>`<button type="button" class="button secondary" data-reel="${action}" ${extra}>${label}</button>`;
  const area=(key,label,value='',extra='')=>`<label for="reel-${key}">${label}</label><textarea id="reel-${key}" name="${key}" rows="3" ${extra}>${esc(value)}</textarea>`;
  const field=(key,label,value='',extra='')=>`<label for="reel-${key}">${label}</label><input id="reel-${key}" name="${key}" value="${esc(value)}" ${extra}>`;
  const data=()=>({version:record.version,brief_version:record.brief?.version||0,agreement_version:record.agreement.version});
  const request=async(action,body,method='POST')=>{
    const id=selected, base='/api/deal-workspace/'+encodeURIComponent(id)+'/reel';
    let result=await api(base+action,{method,headers:{'Idempotency-Key':crypto.randomUUID()},body:JSON.stringify(body)});
    if(!result.job_id)return result;
    const job=result.job_id, deadline=Date.now()+240000;
    while(Date.now()<deadline){
      q('reel-progress').textContent=result.status==='queued'?'Your suggestion is queued. Your saved versions are unchanged.':'Drafting your suggestion. You will review it before saving or sharing.';
      await new Promise(resolve=>setTimeout(resolve,1000));
      if(selected!==id)throw new Error('This suggestion belongs to the previous deal. Open that deal to continue.');
      result=await api(base+'/jobs/'+encodeURIComponent(job));
      if(result.status==='done')return result.result;
    }
    throw new Error('Drafting is taking longer than expected. Your saved work is unchanged. Reload this deal to continue.');
  };
  const blocked=()=>!!record?.blocker;
  function error(e){q('reel-error').textContent=e.message||e;toast(e.message||e,true);}
  function setBusy(value){busy=value;root().querySelectorAll('button,input,select,textarea').forEach(el=>{if(value){el.dataset.wasDisabled=String(el.disabled);el.disabled=true;}else if('wasDisabled' in el.dataset){el.disabled=el.dataset.wasDisabled==='true';delete el.dataset.wasDisabled;}});q('reel-progress').textContent=value?'Working on this script. Your saved versions stay available.':'';}
  function canDiscard(){return !(briefDirty||draftDirty)||confirm('Leave without saving your brief or script edits?');}
  window.reelCanLeave=next=>{
    if(view!=='reel-script')return true;
    if(busy){toast('Wait for the script action to finish.');return false;}
    if(next==='reel-script')return true;
    if(!canDiscard())return false;
    briefDirty=draftDirty=false;return true;
  };
  window.reelOpenDeal=id=>{
    if(busy)return false;
    if(view==='reel-script'&&!canDiscard())return false;
    const previous=selected;selected=id;
    if(navigate('reel-script')===false){selected=previous;return false;}
    return true;
  };
  window.addEventListener('beforeunload',e=>{if(briefDirty||draftDirty){e.preventDefault();e.returnValue='';}});

  function renderBrief(){
    const b=record.brief?.data||{title:(record.agreement.terms.brand||'Campaign')+' Reel',product:'',audience:'',objective:'',cta:'',avoid:'',creator_notes:'',key_points:[],required_wording:[],language:'english',duration:30};
    return `<details class="brand-panel reel-brief" ${!record.brief_current?'open':''}><summary><strong>${record.brief_current?'Reviewed brief · Revision '+record.brief.version:'Review the Reel brief'}</strong></summary><p class="brand-muted">This workspace covers one Reel from this deal. Product points and required wording must come from the brand or your own verified information.</p><div class="brand-note"><strong>Confirmed deliverables</strong><p>${esc(record.agreement.terms.deliverables||'Confirm the agreement first.')}</p><strong>Usage rights</strong><p>${esc(record.agreement.terms.usage_rights||'Not confirmed')}</p></div><form id="reel-brief-form"><fieldset ${blocked()?'disabled':''}><legend class="sr-only">Reviewed creative brief</legend>
      <h3>1. Start with the campaign brief</h3>${area('source_text','Original campaign brief',b.source_text||'','maxlength="8000" placeholder="Paste the brief from the brand email, message or document"')}
      <p class="brand-muted">Keep the original here for reference. Suggest brief details sends this text to Anthropic, with OpenAI as backup. Remove private contact or payment details first. Suggestions are not verified facts.</p>${button('extract','Suggest brief details')}<p id="reel-extraction-note" role="status"></p>
      <h3>2. Review the campaign facts</h3>${field('title','Reel title',b.title,'maxlength="120" required')}${field('product','Product or service',b.product,'maxlength="120" required')}${field('audience','Who is watching?',b.audience,'maxlength="200" required')}${area('objective','What should the audience understand or do?',b.objective,'maxlength="300" required')}
      <div class="brand-fields"><div><label for="reel-language">Spoken language</label><select id="reel-language" name="language"><option value="english" ${b.language==='english'?'selected':''}>English</option><option value="hinglish" ${b.language==='hinglish'?'selected':''}>Hinglish, Roman letters</option></select></div><div><label for="reel-duration">Target length</label><select id="reel-duration" name="duration">${[15,30,45,60].map(n=>`<option value="${n}" ${b.duration===n?'selected':''}>${n} seconds</option>`).join('')}</select></div></div>
      ${area('key_points','Confirmed product points, one per line',b.key_points.join('\n'),'maxlength="963" required')}
      <p class="brand-muted">Up to four points, 240 characters each. Include only claims you can support.</p>
      ${area('required_wording','Exact wording the brand requires, one per line',b.required_wording.join('\n'),'maxlength="482"')}
      <p class="brand-muted">Up to three lines, 160 characters each. These lines stay unchanged in either language.</p>
      ${field('cta','Call to action',b.cta,'maxlength="180" required')}${area('avoid','Things to avoid',b.avoid,'maxlength="400"')}${area('creator_notes','Speaking style and filming preferences',b.creator_notes,'maxlength="300" placeholder="For example, conversational and easy to film at home"')}
      <h3>3. Make it your story</h3>${area('creator_story','Your story or real experience',b.creator_story||'','maxlength="600" placeholder="For example, I am the friend everyone asks for weekend recommendations"')}${area('filming_setup','How will you film it?',b.filming_setup||'','maxlength="300" placeholder="For example, alone at home, talking to camera with my saved restaurant lists"')}${area('creative_angle','Chosen story angle and brand transition',b.creative_angle||'','maxlength="800"')}${area('selected_hook','Opening line you want to use',b.selected_hook||'','maxlength="300"')}
      <p class="brand-muted">Personal context guides the story. It does not confirm product claims or personal use. Save this brief to explore angles and hooks below.</p>
      <label class="deal-confirm"><input type="checkbox" name="reel_confirmed" required><span>This Reel is included in the confirmed deliverables.</span></label><label class="deal-confirm"><input type="checkbox" name="reviewed" required><span>I reviewed the product points, required wording, language and call to action.</span></label>
      <button class="button primary" type="submit">Save reviewed brief</button><p class="brand-muted">Save or discard script edits before changing the brief. A changed brief requires a new script version and another sharing review.</p></fieldset></form>
      ${record.latest_message?`<details><summary>Latest brand message</summary><p class="reel-preserve">${esc(record.latest_message.body)}</p></details>`:''}</details>`;
  }
  function asContinuous(value){
    if('text' in value)return clone(value);
    return {text:value.scenes.map(s=>s.spoken).filter(Boolean).join('\n\n'),caption:value.caption,disclosure:/\b(ad|sponsored)\b/i.test(value.scenes[0].on_screen)?'Ad':'',shots:value.scenes.filter(s=>s.visual||s.on_screen).map(s=>({direction:s.visual,on_screen:s.on_screen})),conversation:[]};
  }
  function shotCard(shot,i){return `<section class="reel-shot" data-shot="${i}"><div class="deal-panel-heading"><h4>Shot note ${i+1}</h4>${button('remove-shot','Remove',`data-index="${i}"`)}</div><label for="reel-shot-${i}">What to film</label><textarea id="reel-shot-${i}" rows="3" maxlength="400" data-shot-field="direction">${esc(shot.direction)}</textarea><label for="reel-shot-screen-${i}">On screen text, if needed</label><textarea id="reel-shot-screen-${i}" rows="2" maxlength="300" data-shot-field="on_screen">${esc(shot.on_screen)}</textarea></section>`;}
  function renderEditor(){
    const ready=record.brief_current&&!blocked();
    return `<details class="brand-panel" ${concepts.length?'open':''}><summary><strong>Explore angles and hooks, optional</strong></summary><p class="brand-muted">Choose an idea for your reviewed brief, or go straight to your script.</p>${button('concepts','Suggest angles and hooks',ready?'':'disabled')}<div id="reel-concepts">${concepts.map((c,i)=>`<section class="reel-concept"><h3>${esc(c.title)}</h3><p><strong>Hook:</strong> ${esc(c.hook)}</p><p>${esc(c.story)}</p><p><strong>Brand transition:</strong> ${esc(c.brand_bridge)}</p>${button('choose-concept','Use this angle',`data-index="${i}"`)}</section>`).join('')}</div></details><div class="brand-panel"><h2>Your Reel script</h2><p>Write it as you would say it. Edit the whole script here, or describe a change below.</p><div class="brand-actions">${button('generate',draft?'Draft again with AI':'Draft with AI',ready?'':'disabled')}${button('starter','Create editable starter',ready?'':'disabled')}${button('reload','Reload saved work')}</div><details class="reel-ai-note"><summary>What AI receives</summary><p class="brand-muted">Drafting sends your reviewed brief and brand name to Anthropic, with OpenAI as backup. Revisions also send the script and revision conversation. A starter does not contact an AI service.</p></details><p id="reel-origin" class="brand-muted"></p></div>`+
      (!draft?'<div class="brand-panel"><h3>Start with your story</h3><p>Review the brief above, then create one editable script for this Reel.</p></div>':
      `<fieldset id="reel-script-editor" ${ready?'':'disabled'}><legend class="sr-only">Reel script editor</legend><div class="brand-panel reel-writing"><label for="reel-text">Spoken script</label><textarea id="reel-text" rows="16" maxlength="6000" placeholder="Your full script, in your own voice">${esc(draft.text)}</textarea><p id="reel-timing" class="brand-muted"></p><p class="brand-muted">Read it aloud to check the length, flow and claims.</p></div>${renderRevision()}<details class="brand-panel"><summary><strong>Caption and disclosure</strong></summary>${area('caption','Caption',draft.caption,'maxlength="1200"')}${field('disclosure','Disclosure to display from the start',draft.disclosure,'maxlength="80"')}<p class="brand-muted">Use Ad or Sponsored. A natural brand transition still needs a clear sponsorship disclosure.</p></details><div class="brand-panel reel-shots"><h3>Shot directions, optional</h3><p class="brand-muted">Once the script reads the way you want, save it and add filming notes here. Shot directions are not needed to approve a script.</p>${button('shots',shotsOpen?'Close shot directions':draft.shots.length?'View shot directions':'Plan shots')}${shotsOpen?`<p class="brand-note">Check these notes whenever you change the script. They are included in the final sharing review.</p>${draft.shots.map(shotCard).join('')}${button('add-shot','Add shot note',draft.shots.length>=8?'disabled':'')}`:''}</div><div class="brand-panel reel-save"><p id="reel-save-state" role="status"></p><div class="brand-actions"><button type="button" class="button primary" data-reel="save">Save version</button>${button('preview','Review for sharing')}</div><div class="brand-actions">${button('copy','Copy approved script')}${button('download','Download approved script')}</div><p class="brand-muted">Your revision conversation stays private. Approval prepares this exact version for sharing and does not send a message or record brand approval.</p></div></fieldset>`);
  }
  function renderRevision(){return `<div class="brand-panel reel-conversation"><h3>Refine it together</h3><div class="reel-messages" role="log" aria-label="Applied revisions">${draft.conversation.length?draft.conversation.map(m=>`<div class="reel-message creator"><strong>You</strong><p>${esc(m.feedback)}</p></div><div class="reel-message"><strong>Script assistant</strong><p>${esc(m.reply)}</p></div>`).join(''):'<p class="brand-muted">Try “Keep my opening, shorten the examples, and make the ending more playful.”</p>'}</div>${area('feedback','What would you like to change?',revisionFeedback,'maxlength="1200" placeholder="Tell me what to adjust in this script"')}<details><summary>Keep exact wording, optional</summary>${area('keep-lines','Paste passages to keep unchanged, one per line',keptPassages,'maxlength="6407"')}<p class="brand-muted">Copy the exact wording from your current script.</p></details><p class="brand-muted">Review each suggestion before applying it. Saving a version keeps your script and the latest 20 applied revisions. Campaign facts still come from the reviewed brief.</p>${button('revise','Suggest revision')}</div>`;}
  function render(){
    root().innerHTML=window.dealWorkspaceHeader(record.deal,'script')+
      `<p id="reel-error" class="form-error" role="alert"></p><p id="reel-progress" role="status" aria-live="polite"></p>`+
      (record.blocker?`<p class="brand-note warning">${esc(record.blocker)}</p>`:'')+
      (record.brief&&!record.brief_current&&!record.blocker?'<p class="brand-note warning">The agreement changed. Review and confirm the brief again before drafting or sharing.</p>':'')+
      (record.script&&record.brief_current&&!record.script_current?'<p class="brand-note warning">This script uses an earlier brief. Update the script and save a new version before sharing.</p>':'')+
      `<div class="reel-layout"><div>${renderBrief()}${renderEditor()}</div><aside class="brand-panel reel-history"><h2>Saved versions</h2><p class="brand-muted">Saved versions are kept unchanged. Opening a version does not replace your editor.</p>${record.history.length?`<ol>${record.history.map(v=>`<li>${button('history','Version '+v.version,`data-version="${v.version}"`)}<small>Brief ${v.brief_version} · ${esc(new Date(v.created_at*1000).toLocaleString())}${v.approved_at?' · Approved by you for sharing':''}</small></li>`).join('')}</ol>`:'<p>No saved versions yet.</p>'}<p class="brand-muted">This Reel’s script history stays separate from content delivery and payment records.</p></aside></div>`;
    updateState();
  }
  function updateState(){
    q('reel-brief-form').querySelector('fieldset').disabled=blocked()||draftDirty;
    if(!draft)return;
    q('reel-script-editor').disabled=blocked()||!record.brief_current||briefDirty;
    const words=draft.text.trim().split(/\s+/).filter(Boolean).length;
    const seconds=record.brief?.data.duration||0;
    q('reel-timing').textContent=`${words} spoken words · Target ${seconds} seconds · About ${Math.round(words/2.3)} seconds at a conversational pace`+(words>seconds*2.5?' · Consider trimming after reading aloud.':'');
    root().querySelector('[data-reel="shots"]').disabled=!shotsOpen&&(draftDirty||!record.script_current);
    const changed=briefDirty||draftDirty,approved=record.script_current&&record.script?.approved_at&&!changed;
    q('reel-save-state').textContent=changed?'Unsaved changes. Save a version before reviewing or sharing.':!record.script_current?'Save a version for the current reviewed brief.':approved?`Version ${record.version} approved by you for sharing.`:`Version ${record.version} saved. Review it before sharing.`;
    root().querySelectorAll('[data-reel="copy"],[data-reel="download"]').forEach(el=>el.disabled=!approved||blocked());
  }
  async function load(){
    const token=++epoch,id=selected;
    const next=await api('/api/deal-workspace/'+encodeURIComponent(id)+'/reel');
    if(token!==epoch||selected!==id||view!=='reel-script')return;
    record=next;draft=record.script?asContinuous(record.script.data):null;briefDirty=draftDirty=false;concepts=[];shotsOpen=false;revisionFeedback=keptPassages='';pendingRevision=pendingExtraction=null;render();
  }
  function cleanSaved(){if(briefDirty||draftDirty)throw new Error('Save your reviewed brief and script changes before sharing.');if(!record.script_current)throw new Error('Save a script version for the current reviewed brief first.');}
  function documentHtml(doc){
    if(doc.scenes){let at=0;return `<h3>${esc(doc.title)}</h3><p>${esc(doc.brand)} · Version ${esc(String(doc.version))} · ${esc(doc.language)} · ${doc.duration} seconds</p><p class="brand-muted">Original saved format. Use as a new draft to edit this as one script.</p>${doc.scenes.map((s,i)=>{const start=at;at+=s.seconds;return `<section class="reel-review-scene"><h4>Scene ${i+1} · ${start}s to ${at}s</h4><p class="reel-preserve">Spoken: ${esc(s.spoken||'(No spoken line)')}</p><p class="reel-preserve">Visual: ${esc(s.visual||'(No direction)')}</p><p class="reel-preserve">On screen: ${esc(s.on_screen||'(None)')}</p></section>`;}).join('')}<h4>Caption</h4><p class="reel-preserve">${esc(doc.caption||'(No caption)')}</p>`;}
    const script=asContinuous(doc);return `<h3>${esc(doc.title)}</h3><p>${esc(doc.brand)} · Version ${esc(String(doc.version))} · ${doc.language==='hinglish'?'Hinglish':'English'} · Target ${doc.duration} seconds</p><p><strong>Display from the start:</strong> ${esc(script.disclosure||'(Missing disclosure)')}</p><h4>Spoken script</h4><p class="reel-preserve reel-review-text">${esc(script.text)}</p><h4>Caption</h4><p class="reel-preserve">${esc(script.caption||'(No caption)')}</p>${script.shots.length?`<h4>Optional shot directions</h4>${script.shots.map((s,i)=>`<section class="reel-review-scene"><strong>Shot note ${i+1}</strong><p class="reel-preserve">${esc(s.direction)}</p><p class="reel-preserve">On screen: ${esc(s.on_screen||'(None)')}</p></section>`).join('')}`:''}`;}
  async function perform(action,el){
    if(action==='reload'){if(!canDiscard())return;await load();return;}
    if(action==='extract'){
      if(draftDirty)throw new Error('Save or discard script edits before reviewing another brief.');
      const source=q('reel-source_text').value.trim();if(!source)throw new Error('Paste the original campaign brief first.');
      const result=await request('/extract-brief',{...data(),source_text:source});
      pendingExtraction=result;
      const labels={title:'Reel title',product:'Product or service',audience:'Audience',objective:'Objective',cta:'Call to action',avoid:'Things to avoid',key_points:'Quoted product points',required_wording:'Required wording'};
      q('reel-extraction-content').innerHTML=Object.entries(result.suggestion).map(([key,value])=>`<h3>${esc(labels[key])}</h3><p class="reel-preserve">${esc((Array.isArray(value)?value.join('\n'):value)||'Not supplied. Add this if needed.')}</p>`).join('')+'<h3>Questions to resolve</h3><p class="reel-preserve">'+esc(result.questions.join('\n')||'Check all details against the source.')+'</p>';
      q('reel-extraction-dialog').showModal();return;
    }
    if(action==='concepts'){
      if(briefDirty||draftDirty)throw new Error('Save your brief and script edits before exploring angles.');
      const result=await request('/concepts',data());concepts=result.concepts;render();return;
    }
    if(action==='choose-concept'){
      if(briefDirty||draftDirty)throw new Error('Save or discard existing edits before choosing an angle.');
      const c=concepts[Number(el.dataset.index)];q('reel-creative_angle').value=c.story+'\nBrand transition: '+c.brand_bridge;q('reel-selected_hook').value=c.hook;
      briefDirty=true;q('reel-brief-form').querySelectorAll('input[type="checkbox"]').forEach(c=>c.checked=false);root().querySelector('.reel-brief').open=true;q('reel-creative_angle').focus();toast('Angle added to your brief. Review and save it before drafting.');return;
    }
    if(action==='revise'){
      if(briefDirty)throw new Error('Review and save brief changes first.');
      if(!record.script_current&&record.script)throw new Error('Save a version for the current brief before refining it.');
      const feedback=q('reel-feedback').value.trim();if(!feedback)throw new Error('Describe the change you want.');
      const keep_lines=q('reel-keep-lines').value.split('\n').map(s=>s.trim()).filter(Boolean);
      const result=await request('/revise',{...data(),script:draft,feedback,keep_lines});
      pendingRevision=result.script;q('reel-revision-content').innerHTML='<p class="brand-note">'+esc(pendingRevision.conversation.at(-1)?.reply||'Review this suggestion.')+'</p>'+documentHtml({title:record.brief.data.title,brand:record.agreement.terms.brand,language:record.brief.data.language,duration:record.brief.data.duration,version:'unsaved suggestion',...pendingRevision});q('reel-revision-dialog').showModal();return;
    }
    if(action==='generate'||action==='starter'){
      if(briefDirty)throw new Error('Review and save your brief changes first.');
      if(draftDirty&&!confirm('Replace your unsaved script edits with a new draft? Saved versions are kept.'))return;
      const result=await request('/generate',{...data(),mode:action==='generate'?'ai':'starter',format:'continuous'});
      draft=result.script;draftDirty=true;revisionFeedback=keptPassages='';shotsOpen=false;render();q('reel-origin').textContent=result.source==='starter'?'Editable starter. Reviewed brand wording is copied exactly. Adapt the spoken lines to your voice.':'AI suggestion. Check language, facts and brand wording, then save a version.';return;
    }
    if(action==='save'){
      if(briefDirty)throw new Error('Review and save brief changes before saving the script.');
      await request('/versions',{...data(),script:draft});await load();toast('Script version saved. Nothing was shared.');return;
    }
    if(action==='preview'){
      cleanSaved();preview=await request('/preview',data());q('reel-preview-content').innerHTML=documentHtml(preview.document);
      q('reel-approved').checked=false;q('reel-preview-error').textContent='';q('reel-preview').showModal();return;
    }
    if(action==='copy'||action==='download'){
      cleanSaved();const exported=await request('/export',data());
      if(action==='copy'){try{await navigator.clipboard.writeText(exported.text);}catch{throw new Error('Clipboard access is unavailable. Download the approved script instead.');}toast('Approved script copied. Check the recipient before sharing.');}
      else{const url=URL.createObjectURL(new Blob([exported.text],{type:'text/plain;charset=utf-8'})),a=document.createElement('a');a.href=url;a.download=exported.filename;document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);toast('Approved script downloaded. Nothing was sent.');}return;
    }
    if(action==='history'){
      oldVersion=await api('/api/deal-workspace/'+selected+'/reel/versions/'+el.dataset.version);
      q('reel-history-content').innerHTML=documentHtml({title:oldVersion.brief.data.title,brand:oldVersion.brand,language:oldVersion.brief.data.language,duration:oldVersion.brief.data.duration,version:oldVersion.script.version,...oldVersion.script.data});
      q('reel-restore').disabled=!record.brief_current||blocked();q('reel-history-dialog').showModal();return;
    }
    if(action==='shots'){
      if(!shotsOpen){cleanSaved();}shotsOpen=!shotsOpen;render();return;
    }
    if(action==='add-shot'||action==='remove-shot'){
      if(briefDirty)throw new Error('Save brief changes first.');
      if(action==='add-shot'&&draft.shots.length<8)draft.shots.push({direction:'',on_screen:''});
      if(action==='remove-shot')draft.shots.splice(Number(el.dataset.index),1);
      draftDirty=true;render();
    }
  }
  document.addEventListener('click',async e=>{
    const el=e.target.closest('[data-reel]');if(!el||busy)return;
    try{setBusy(true);q('reel-error').textContent='';await perform(el.dataset.reel,el);}catch(err){error(err);}finally{setBusy(false);updateState();}
  });
  document.addEventListener('input',e=>{
    if(!e.target.closest('#view-reel-script'))return;
    if(e.target.closest('#reel-brief-form')&&e.target.type!=='checkbox'){briefDirty=true;q('reel-brief-form').querySelectorAll('input[type="checkbox"]').forEach(c=>c.checked=false);}
    if(e.target.id==='reel-feedback')revisionFeedback=e.target.value;
    if(e.target.id==='reel-keep-lines')keptPassages=e.target.value;
    const shot=e.target.closest('[data-shot]');
    if(shot){draft.shots[Number(shot.dataset.shot)][e.target.dataset.shotField]=e.target.value;draftDirty=true;}
    for(const key of ['text','caption','disclosure'])if(e.target.id==='reel-'+key){draft[key]=e.target.value;draftDirty=true;}
    updateState();
  });
  document.addEventListener('submit',async e=>{
    if(e.target.id!=='reel-brief-form')return;e.preventDefault();if(busy)return;
    const values=Object.fromEntries(new FormData(e.target)),reviewed=values.reviewed==='on',included=values.reel_confirmed==='on';
    values.duration=Number(values.duration);for(const key of ['key_points','required_wording'])values[key]=values[key].split('\n').map(s=>s.trim()).filter(Boolean);
    delete values.reviewed;delete values.reel_confirmed;
    try{if(draftDirty)throw new Error('Save or discard your script edits before changing the brief.');setBusy(true);
      await request('/brief',{brief:values,reviewed,reel_confirmed:included,brief_version:record.brief?.version||0,agreement_version:record.agreement.version,deal_version:record.deal.version,message_id:record.latest_message?.id||null},'PUT');
      await load();toast('Brief reviewed. You can now draft this Reel.');
    }catch(err){error(err);}finally{setBusy(false);}
  });
  document.querySelector('main').insertAdjacentHTML('beforeend','<section id="view-reel-script" class="view brand-view" hidden></section>');
  document.body.insertAdjacentHTML('beforeend',`<dialog id="reel-extraction-dialog" class="reel-dialog" aria-labelledby="reel-extraction-title"><h2 id="reel-extraction-title">Review suggested brief details</h2><p>These suggestions will replace the campaign fact fields in your editor. Your saved brief, personal story, language and target length stay unchanged until you review and save.</p><div id="reel-extraction-content"></div><div class="brand-actions"><button type="button" class="button secondary" id="reel-extraction-close">Keep current details</button><button type="button" class="button primary" id="reel-extraction-apply">Use suggested details</button></div></dialog>`);
  q('reel-extraction-close').onclick=()=>{q('reel-extraction-dialog').close();pendingExtraction=null;};
  q('reel-extraction-dialog').addEventListener('cancel',()=>{pendingExtraction=null;});
  q('reel-extraction-apply').onclick=()=>{if(busy||!pendingExtraction)return;for(const [key,value] of Object.entries(pendingExtraction.suggestion))q('reel-'+key).value=Array.isArray(value)?value.join('\n'):value;briefDirty=true;q('reel-brief-form').querySelectorAll('input[type="checkbox"]').forEach(c=>c.checked=false);q('reel-extraction-note').textContent='Suggested details, not saved. Check each fact against the original. '+pendingExtraction.questions.join(' ');pendingExtraction=null;q('reel-extraction-dialog').close();updateState();};
  document.body.insertAdjacentHTML('beforeend',`<dialog id="reel-revision-dialog" class="reel-dialog" aria-labelledby="reel-revision-title"><h2 id="reel-revision-title">Review suggested revision</h2><p>Your current draft and saved versions remain unchanged until you apply this suggestion. Check the facts and read the lines aloud.</p><div id="reel-revision-content"></div><div class="brand-actions"><button type="button" class="button secondary" id="reel-revision-close">Keep current draft</button><button type="button" class="button primary" id="reel-revision-apply">Use this revision</button></div></dialog>`);
  q('reel-revision-close').onclick=()=>{q('reel-revision-dialog').close();pendingRevision=null;};
  q('reel-revision-dialog').addEventListener('cancel',()=>{pendingRevision=null;});
  q('reel-revision-apply').onclick=()=>{if(busy||!pendingRevision)return;draft=clone(pendingRevision);draftDirty=true;shotsOpen=false;revisionFeedback=keptPassages='';pendingRevision=null;q('reel-revision-dialog').close();render();toast('Revision applied to your draft. Save a version, then review it before sharing.');};
  document.body.insertAdjacentHTML('beforeend',`<dialog id="reel-preview" class="reel-dialog" aria-labelledby="reel-preview-title"><h2 id="reel-preview-title">Review before sharing</h2><p>Only the script shown below goes into the sharing copy. Check the wording, claims, required lines and disclosure.</p><div id="reel-preview-content"></div><label class="deal-confirm"><input id="reel-approved" type="checkbox"><span>I reviewed this exact version and approve it for sharing with the brand.</span></label><p id="reel-preview-error" class="form-error" role="alert"></p><div class="brand-actions"><button type="button" class="button secondary" id="reel-preview-close">Keep editing</button><button type="button" class="button primary" id="reel-preview-approve">Approve for sharing</button></div></dialog><dialog id="reel-history-dialog" class="reel-dialog" aria-label="Saved script version"><p>This saved version stays unchanged. Use it as a new draft to make edits against your current brief.</p><div id="reel-history-content"></div><div class="brand-actions"><button type="button" class="button secondary" id="reel-history-close">Close</button><button type="button" class="button primary" id="reel-restore">Use as new draft</button></div></dialog>`);
  q('reel-preview-close').onclick=()=>{q('reel-preview').close();preview=null;};
  q('reel-preview-approve').onclick=async()=>{
    if(!preview||busy)return;
    if(!q('reel-approved').checked){q('reel-preview-error').textContent='Check the review confirmation before approving.';return;}
    try{busy=true;q('reel-preview-approve').disabled=true;q('reel-preview-close').disabled=true;
      const result=await request('/approve',{approved:true,review_token:preview.review_token});
      q('reel-preview').close();preview=null;await load();toast('Version '+result.version+' approved for sharing. Nothing was sent.');
    }catch(err){q('reel-preview-error').textContent=err.message;}finally{busy=false;q('reel-preview-approve').disabled=false;q('reel-preview-close').disabled=false;}
  };
  q('reel-preview').addEventListener('cancel',e=>{if(busy)e.preventDefault();else preview=null;});
  q('reel-history-close').onclick=()=>q('reel-history-dialog').close();
  q('reel-restore').onclick=()=>{if(briefDirty){toast('Save or discard brief changes before restoring a script.',true);return;}if(draftDirty&&!confirm('Replace unsaved script edits with this saved version?'))return;draft=asContinuous(oldVersion.script.data);draftDirty=true;q('reel-history-dialog').close();render();};
  window.addEventListener('replylane:view',e=>{if(e.detail!=='reel-script'){++epoch;return;}if(!selected){navigate('brands');return;}root().innerHTML='<p class="brand-loading">Loading the Reel workspace…</p>';load().catch(err=>{root().innerHTML=`<p class="form-error">${esc(err.message)}</p>`;});});
})();
