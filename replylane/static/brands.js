/* Campaign replies are saved locally. Only an explicit preview confirmation sends. */
(() => {
  const q=id=>document.getElementById(id), post=(path,data)=>api(path,{method:'POST',body:JSON.stringify(data||{})});
  let overview=null,otherMessages=[],removedMessages=[],lastRemoval=null,detail=null,selected='',tab='attention',search='',channel='all',stage='active',dirty=false,dealDirty=false,draftDirty=false,busy=false,internalNav=false,preview=null,poll=null,suggestionKitVersion=0,paymentContext=null,clearPaymentContext=false;
  let draggedCard=null,pendingMove=null,lastMove=null,ignoreCardClickUntil=0,dragScrollFrame=0,dragScrollDirection=0;
  let statusPending=false,boardOrigin=null;
  try{selected=sessionStorage.getItem('justcreate.currentDeal')||'';}catch{}
  const boardGroups=[
    {key:'new',name:'New enquiries',stages:['new']},
    {key:'conversation',name:'In conversation',stages:['negotiating']},
    {key:'work',name:'Work in progress',stages:['confirmed','content_due']},
    {key:'payment',name:'Posted & payment',stages:['posted','payment_pending']},
    {key:'closed',name:'Closed',stages:['paid','declined','archived']}
  ];
  const cardName=row=>row.brand||row.subject||row.name||'Enquiry';
  const groupFor=value=>boardGroups.find(group=>group.stages.includes(value));
  const channelName={instagram:'Instagram DM',email:'Email',whatsapp:'WhatsApp',manual:'Imported enquiry'};
  const paymentNames={not_agreed:'Not agreed',unpaid:'Unpaid',part_paid:'Partly paid',paid:'Paid'};
  const statusNames={pending:'Waiting for a draft',processing:'Preparing a draft',deferred:'Drafting will resume',manual:'Manual review needed',ready:'Draft ready to review'};
  const fmtDate=t=>t?new Date(t*1000).toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'}):'Not yet';
  const money=(v,c='INR')=>{try{return new Intl.NumberFormat(undefined,{style:'currency',currency:c,maximumFractionDigits:0}).format(Number(v)||0);}catch{return c+' '+v;}};
  const button=(action,label,kind='secondary',extra='')=>`<button type="button" class="button ${kind}" data-brand="${action}" ${extra}>${label}</button>`;
  const header=(title,copy,actions='')=>`<div class="brand-heading"><div><p class="eyebrow">Your business</p><h1>${title}</h1><p>${copy}</p></div><div class="brand-actions">${actions}</div></div>`;
  window.brandDealHeading=(title,copy,actions)=>`
    <div class="campaign-tools">
      <button type="button" class="button secondary" data-brand="back-board">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 12H4m7-7-7 7 7 7"/></svg>
        Back to deals
      </button>
      ${actions}
    </div>
    <div class="brand-heading"><div><h1>${esc(title)}</h1><p>${esc(copy)}</p></div></div>`;
  const tag=c=>`<span class="brand-tag ${esc(c)}">${esc(channelName[c])}</span>`;
  function go(next){internalNav=true;try{return navigate(next);}finally{internalNav=false;}}
  function failure(e){toast(e.message,true);const el=q(view==='brands'?'brand-board-error':'brand-error');if(el)el.textContent=e.message;}
  function controls(value){busy=value;document.querySelectorAll('[data-brand],#brand-deal-form button,#brand-import-form button,#brand-gmail-form button').forEach(el=>el.disabled=value||(view==='brand-detail'&&detail?.deal.dismissed_at&&['analyze','save-draft','preview','personalize','copy-draft'].includes(el.dataset.brand)));}
  window.brandCanLeave=next=>{if(next===view)return true;if(view==='brands-connections'&&window.whatsappCanLeave&&!window.whatsappCanLeave())return false;if(busy&&!internalNav){toast('Wait for the current campaign action to finish.');return false;}if(dirty&&!confirm('Leave without saving your campaign changes?'))return false;dirty=false;return true;};
  window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue='';}});
  function empty(title,copy,action=''){return `<div class="brand-empty"><h2>${title}</h2><p>${copy}</p>${action}</div>`;}
  const assistantStatus=ai=>(ai.state==='paused'?'Draft assistant paused':ai.ready?'Draft assistant ready':'Draft assistant needs setup')+' · Preview before sending';
  function healthNotes(){return (overview.worker_error?`<div class="brand-note warning">${esc(overview.worker_error)}</div>`:'')+(overview.classification_notice?`<div class="brand-note warning">${esc(overview.classification_notice.replaceAll('Local Qwen', 'The draft assistant'))} Unreviewed enquiries are available in Needs attention.</div>`:'');}
  function connectionsStrip(){return '<span id="brand-ai-status" hidden></span>';}
  async function refreshStatus(){
    if(statusPending||view!=='brands'||document.hidden||q('workspace').hidden||!overview)return;
    statusPending=true;
    const current=overview;
    try{
      const status=await api('/api/brands/status');
      if(view!=='brands'||overview!==current)return;
      overview.connections.qwen=status.connections.qwen;
      overview.classification_notice=status.classification_notice;
      overview.worker_error=status.worker_error;
      q('brand-ai-status').textContent=assistantStatus(status.connections.qwen);
      q('brand-health-notices').innerHTML=healthNotes();
    }catch(error){/* The main connection indicator reports request failures. */}
    finally{statusPending=false;}
  }
  async function loadOverview(){
    const origin=boardOrigin;
    boardOrigin=null;
    const [data,attention]=await Promise.all([api('/api/brands'),api('/api/deal-workspace/attention')]);
    overview={...data,attention};
    if(tab==='other')otherMessages=(await api('/api/brands?view=other')).deals;
    if(tab==='removed')removedMessages=(await api('/api/brands?view=removed')).deals;
    renderOverview();
    if(!origin||view!=='brands')return;
    const card=q('brand-results').querySelector(`[data-brand="open"][data-id="${CSS.escape(origin.id)}"]`);
    if(!card)return;
    const board=card.closest('.brand-board');
    if(board)board.scrollLeft=origin.left;
    window.scrollTo({top:origin.top,behavior:'instant'});
    card.focus({preventScroll:true});
  }
  function mailboxOptions(){
    const addresses=new Set((overview.connections.gmail?.mailboxes||[]).map(box=>box.account));
    for(const row of [...overview.deals,...otherMessages,...removedMessages]){
      if(row.channel==='email'&&row.account)addresses.add(row.account);
    }
    if(channel.startsWith('email:')&&!addresses.has(channel.slice(6)))channel='all';
    if(addresses.size<2&& !channel.startsWith('email:'))return '';
    return `<optgroup label="Gmail accounts">${[...addresses].map(account=>
      `<option value="email:${esc(account)}" ${channel==='email:'+account?'selected':''}>${esc(account)}</option>`).join('')}</optgroup>`;
  }
  function renderOverview(){
    const accounts=mailboxOptions();
    const counts=overview.attention.counts;
    q('view-brands').innerHTML=header('Brand deals','See what needs you now, then keep each deal moving.',button('import','Add enquiry','primary'))+
      (lastRemoval?`<div class="brand-note brand-removal-notice" role="status"><span>Conversation removed from the board.</span>${button('undo-remove','Restore to board')}</div>`:'')+
      (lastMove?`<div class="brand-note brand-removal-notice" role="status"><span>${esc(lastMove.message)}</span>${button('undo-move','Undo move')}</div>`:'')+
      `<div class="section-tabs deal-landing-tabs"><button data-brand="attention" class="${tab==='attention'?'selected':''}" ${tab==='attention'?'aria-current="page"':''}>Needs attention <span class="brand-attention-count">${counts.attention}</span></button><button data-brand="waiting" class="${tab==='waiting'?'selected':''}" ${tab==='waiting'?'aria-current="page"':''}>Waiting on brand <span class="brand-attention-count">${counts.waiting}</span></button><button data-brand="pipeline" class="${tab==='pipeline'?'selected':''}" ${tab==='pipeline'?'aria-current="page"':''}>Pipeline</button></div>`+
      connectionsStrip()+`<div id="brand-health-notices" role="status">${healthNotes()}</div>`+
      `<div class="brand-toolbar"><input type="search" id="brand-search" aria-label="Search brand deals" placeholder="Find a brand or next step" value="${esc(search)}"><select id="brand-channel" aria-label="Filter channel">${[['all','All channels'],...Object.entries(channelName)].map(([v,l])=>`<option value="${v}" ${channel===v?'selected':''}>${esc(l)}</option>`).join('')}${accounts}</select>${!['attention','waiting'].includes(tab)?`<select id="brand-stage" aria-label="Filter stage">${[['active','Active'],['all','All stages'],...Object.entries(overview.stages).filter(([key])=>!['inbox','not_campaign'].includes(key))].map(([v,l])=>`<option value="${v}" ${stage===v?'selected':''}>${esc(l)}</option>`).join('')}</select>`:''}${button('refresh','Refresh')}</div><p id="brand-board-error" class="form-error" role="alert"></p>${tab==='pipeline'?'<p class="brand-muted brand-board-hint">Drag cards between columns, or choose Move on a card.</p>':''}<div id="brand-results"></div><div class="brand-actions deal-secondary-views">${button('other','Other messages',tab==='other'?'primary':'secondary')}${button('removed','Removed',tab==='removed'?'primary':'secondary')}</div>`;
    results();
  }
  function card(r){const movable=tab==='pipeline'&&!r.dismissed_at&&groupFor(r.stage);return `<article class="brand-card" ${movable?`draggable="true" data-brand-card="${esc(r.id)}"`: ''}>${movable?'<span class="brand-drag-handle" aria-hidden="true">⠿</span>':''}<button type="button" class="brand-card-open" data-brand="open" data-id="${esc(r.id)}">${tag(r.channel)}${r.channel==='email'&&r.account?`<small class="gmail-address">${esc(r.account)}</small>`:''}<h3>${esc(r.brand||r.subject||r.name||'New conversation')}</h3><p>${esc(r.name||r.contact||'Contact to add')}</p><p>${esc(brief(r.excerpt||'',105))}</p><footer><span>${r.value?esc(money(r.value,r.currency)):esc(overview.stages[r.stage])}</span>${r.drafts?'<span class="brand-tag review">Review draft</span>':`<span>${esc(relative(r.updated_at))}</span>`}</footer>${r.deadline?'<p>Due '+esc(r.deadline)+'</p>':''}</button><div class="brand-card-actions">${movable?button('move-card','Move','secondary',`data-id="${esc(r.id)}" aria-label="Move ${esc(cardName(r))}"`):''}${button(r.dismissed_at?'restore':'dismiss',r.dismissed_at?'Restore':'Remove','secondary',`data-id="${esc(r.id)}" aria-label="${r.dismissed_at?'Restore':'Remove'} ${esc(r.brand||r.subject||r.name||'conversation')} ${r.dismissed_at?'to':'from'} board"`)}</div></article>`;}
  function results(){
    if(['attention','waiting'].includes(tab)){q('brand-results').innerHTML=window.renderDealAttention(overview.attention,tab,search,channel);return;}
    const rows=tab==='removed'?removedMessages:tab==='other'?otherMessages:overview.deals;
    const list=rows.filter(r=>(channel==='all'||r.channel===channel||(r.channel==='email'&&channel==='email:'+r.account))&&(stage==='all'||(stage==='active'?!['paid','declined','archived'].includes(r.stage):r.stage===stage))).filter(r=>[r.brand,r.name,r.subject,r.contact,r.excerpt,r.channel==='email'?r.account:''].join(' ').toLowerCase().includes(search.toLowerCase()));
    if(!list.length){q('brand-results').innerHTML=empty(tab==='removed'?'No removed conversations.':tab==='other'?'No other messages here.':'Room for your next good thing.',tab==='removed'?'Conversations you remove are saved here. Restore them whenever you want.':tab==='other'?'Unclassified and unrelated messages appear here. Open a genuine enquiry and set its stage to New enquiry to add it to the pipeline.':'Identified campaigns appear here. Other messages includes enquiries awaiting classification.',button('connections','Inbox connections')+' '+button('import','Add an enquiry','primary'));return;}
    if(tab!=='pipeline'){q('brand-results').innerHTML='<div class="brand-list">'+list.map(card).join('')+'</div>';return;}
    q('brand-results').innerHTML='<div class="brand-board" aria-label="Campaign pipeline">'+boardGroups.map(({key,name,stages})=>{const rows=list.filter(r=>stages.includes(r.stage));return `<section class="brand-lane" data-brand-lane="${key}" aria-label="${name}"><h3>${name}<span>${rows.length}</span></h3>${rows.length?rows.map(card).join(''):'<p class="brand-empty-lane">Drop a card here.</p>'}</section>`;}).join('')+'</div>';
  }
  function focusCard(id){document.querySelector(`[data-brand-card="${CSS.escape(id)}"] [data-brand="move-card"]`)?.focus();}
  function showMoveDialog(row,group=null){
    pendingMove={row:{...row},allowed:group?group.stages:boardGroups.flatMap(g=>g.stages)};
    q('brand-move-description').textContent=group?`${cardName(row)} to ${group.name}. Choose its stage.`:`Choose the new stage for ${cardName(row)}.`;
    q('brand-move-stage').innerHTML=(group?'<option value="">Choose a stage</option>':'')+(group?[group]:boardGroups).map(g=>`<optgroup label="${esc(g.name)}">${g.stages.map(value=>`<option value="${value}" ${!group&&value===row.stage?'selected':''}>${esc(value==='declined'?'Declined (move to Removed)':overview.stages[value])}</option>`).join('')}</optgroup>`).join('');
    q('brand-move-error').textContent='';q('brand-move-dialog').showModal();q('brand-move-stage').focus();
  }
  async function moveCard(row,next,{undo=false}={}){
    if(next===row.stage){q('brand-move-dialog').close();focusCard(row.id);return;}
    let updated;
    try{updated=await api('/api/brands/'+encodeURIComponent(row.id)+'/stage',{method:'PATCH',body:JSON.stringify({stage:next,version:row.version})});}
    catch(error){
      // Keep the card in place unless the server confirms the move. Refresh
      // conflicts or ambiguous responses instead of retrying a stale change.
      q('brand-move-dialog').close();
      try{await loadOverview();}catch{}
      throw error;
    }
    if(updated.dismissed_at){
      q('brand-move-dialog').close();
      lastRemoval=updated;lastMove=null;
      overview.deals=overview.deals.filter(r=>r.id!==updated.id);
      renderOverview();return;
    }
    overview.deals=overview.deals.map(r=>r.id===updated.id?{...r,...updated}:r).sort((a,b)=>b.updated_at-a.updated_at);
    const name=groupFor(updated.stage).name;
    const wasFiltered=stage!=='all'&&(stage==='active'?['paid','declined','archived'].includes(updated.stage):stage!==updated.stage);
    if(wasFiltered)stage='all';
    lastMove=undo?null:{row:{...row,...updated},previousStage:row.stage,message:`Moved ${cardName(row)} to ${name}.`};
    q('brand-move-dialog').close();renderOverview();focusCard(updated.id);
    toast((undo?'Move undone.':`Moved to ${name}.`)+(wasFiltered?' Showing all stages so the card stays visible.':''));
  }
  function clearDrag(){
    draggedCard=null;dragScrollDirection=0;cancelAnimationFrame(dragScrollFrame);dragScrollFrame=0;
    document.querySelectorAll('.brand-card.is-dragging,.brand-lane.is-drop-target,.brand-board.is-dragging').forEach(el=>el.classList.remove('is-dragging','is-drop-target'));
  }
  function scrollDrag(){
    const board=document.querySelector('.brand-board');
    if(!draggedCard||!board||!dragScrollDirection){dragScrollFrame=0;return;}
    board.scrollLeft+=dragScrollDirection*12;
    dragScrollFrame=requestAnimationFrame(scrollDrag);
  }
  document.addEventListener('dragstart',event=>{
    const card=event.target.closest('[data-brand-card]');
    if(!card||view!=='brands'||tab!=='pipeline')return;
    const row=overview.deals.find(r=>r.id===card.dataset.brandCard);
    if(busy||!row||row.dismissed_at||!groupFor(row.stage)){event.preventDefault();return;}
    draggedCard={...row};ignoreCardClickUntil=Date.now()+500;
    event.dataTransfer.effectAllowed='move';event.dataTransfer.setData('text/plain',row.id);
    card.classList.add('is-dragging');card.closest('.brand-board').classList.add('is-dragging');
  });
  document.addEventListener('dragover',event=>{
    if(!draggedCard||busy||view!=='brands')return;
    const lane=event.target.closest('[data-brand-lane]'),group=lane&&boardGroups.find(g=>g.key===lane.dataset.brandLane);
    document.querySelectorAll('.brand-lane.is-drop-target').forEach(el=>{if(el!==lane)el.classList.remove('is-drop-target');});
    if(group){event.preventDefault();event.dataTransfer.dropEffect=group.stages.includes(draggedCard.stage)?'none':'move';lane.classList.toggle('is-drop-target',!group.stages.includes(draggedCard.stage));}
    const board=document.querySelector('.brand-board'),bounds=board?.getBoundingClientRect();
    dragScrollDirection=bounds&&event.clientY>=bounds.top&&event.clientY<=bounds.bottom?(event.clientX<bounds.left+48?-1:event.clientX>bounds.right-48?1:0):0;
    if(dragScrollDirection&&!dragScrollFrame)dragScrollFrame=requestAnimationFrame(scrollDrag);
  });
  document.addEventListener('dragleave',event=>{
    const lane=event.target.closest('[data-brand-lane]');
    if(lane&&(!event.relatedTarget||!lane.contains(event.relatedTarget)))lane.classList.remove('is-drop-target');
  });
  document.addEventListener('drop',async event=>{
    if(!draggedCard)return;
    event.preventDefault();
    const row=draggedCard,lane=event.target.closest('[data-brand-lane]'),group=lane&&boardGroups.find(g=>g.key===lane.dataset.brandLane);
    clearDrag();ignoreCardClickUntil=Date.now()+500;
    if(busy||view!=='brands'||!group||group.stages.includes(row.stage))return;
    if(group.stages.length>1){showMoveDialog(row,group);return;}
    try{controls(true);await moveCard(row,group.stages[0]);}catch(error){failure(error);}finally{controls(false);}
  });
  document.addEventListener('dragend',()=>{if(draggedCard)ignoreCardClickUntil=Date.now()+500;clearDrag();});
  document.addEventListener('keydown',event=>{if(event.key==='Escape')clearDrag();});
  async function openDeal(id){if(window.dealWorkspaceCanLeave&&!window.dealWorkspaceCanLeave('brand-detail'))return;if(window.businessCanLeave&&!window.businessCanLeave('brand-detail'))return;suggestionKitVersion=0;paymentContext=null;clearPaymentContext=false;selected=id;detail=await api('/api/brands/'+id);dirty=dealDirty=draftDirty=false;go('brand-detail');renderDetail();await refreshGeneratedReply();}
  window.brandOpenDeal=openDeal;
  function paymentReply(){return !!paymentContext||(!clearPaymentContext&&detail?.drafts.find(r=>r.message_id===detail.messages[0]?.id)?.source==='payment_follow_up');}
  function paymentNote(){
    if(!paymentReply())return '';
    return '<div class="brand-note">Payment follow up. Check the amounts and wording. The balance is checked again before preview or sending.<div class="brand-actions">'+button('refresh-payment','Refresh payment follow up')+button('new-reply','Write another reply')+'</div></div>';
  }
  async function draftPaymentFollowup(){
    const previous=q('brand-draft').value;
    if(previous.trim()&&!confirm('Replace the reply shown here with a payment follow up? Your saved reply stays unchanged until you save or preview.'))return;
    const result=await post('/api/deal-workspace/'+selected+'/payment-follow-up',{deal_version:detail.deal.version,message_id:detail.messages[0].id});
    if(q('brand-draft').value!==previous)throw new Error('Your reply changed while preparing the payment follow up. Your latest edits are still here.');
    paymentContext=result.payment_context;clearPaymentContext=false;suggestionKitVersion=0;
    q('brand-draft').value=result.body;draftDirty=dirty=true;clearTimeout(poll);
    q('brand-kit-note').innerHTML=paymentNote();
    toast('Payment follow up ready to review. Nothing was sent.');
  }
  window.brandOpenPaymentFollowup=async id=>{
    await openDeal(id);
    if(view!=='brand-detail'||selected!==id)return;
    try{controls(true);await draftPaymentFollowup();}finally{controls(false);}
  };
  function field(key,label,value,type='text',attrs=''){return `<label for="brand-${key}">${label}</label><input id="brand-${key}" name="${key}" type="${type}" value="${esc(value)}" ${attrs}>`;}
  function budgetAdvice(personalization){
    const check=personalization?.budget_check;
    if(!check?.suggest_pass&&!check?.suggest_counter)return '';
    const title=check.suggest_pass?'Consider passing':personalization.reply_context?.intent==='counter_budget'?'Suggested counteroffer':'Check the budget';
    const phone=personalization.used?.includes('contact number')?' Includes your phone from Billing details.':'';
    return `<div class="brand-note${check.suggest_pass?' warning':''}" role="status"><strong>${title}</strong><br>${esc(personalization.notes[0])}${phone}</div>`;
  }
  function renderDetail(){
    if(!detail){go('brands');return;}const d=detail.deal,m=detail.messages[0],draft=detail.drafts.find(r=>r.message_id===m.id),a=m.analysis||{};
    const human=detail.reply_window?.mode==='human_agent';
    const generated=['local_qwen','claude_haiku'].includes(draft?.source)&&draft.media_kit_version===detail.media_kit.version;
    const kitNote=generated&&a.personalization?.used?.includes('contact number')?'Includes your phone from Billing details. Check it before sending.':'Uses your saved media kit.';
    const payment=detail.payment_summary;
    const evidence=[['Creator request',a.campaign_evidence],['Brand',a.brand],['Budget mentioned',a.budget],['Deliverables',a.deliverables],['Deadline mentioned',a.deadline]].filter(([,v])=>v);
    q('view-brand-detail').innerHTML=window.dealWorkspaceHeader(d,'conversation',
      `<details class="deal-more"><summary>More actions</summary><div class="brand-actions">${button('reload','Refresh conversation')}${button(d.dismissed_at?'restore':'dismiss',d.dismissed_at?'Restore to board':'Remove from board','secondary',`data-id="${esc(d.id)}"`)}</div></details>`,payment)+
      (d.dismissed_at?'<div class="brand-note">This conversation is in Removed. Restore it to return it to the board.</div>':'')+
      `<p id="brand-error" class="form-error" role="alert"></p><div class="brand-detail-grid"><div><section class="brand-panel"><div class="brand-actions">${tag(d.channel)}<span class="brand-muted">${esc(d.name||d.contact||'Imported enquiry')}${d.channel==='whatsapp'&&m.metadata?.phone?' · '+esc(m.metadata.phone):''}</span></div>${d.channel==='email'?`<p class="gmail-address">Received by ${esc(d.account)}</p>`:''}<h2 class="brand-conversation-title">The conversation</h2>`+
      [...detail.messages.map(x=>({incoming:true,time:x.happened_at,row:x})),...detail.sent.map(x=>({incoming:false,time:x.created_at,row:x}))].sort((a,b)=>a.time-b.time).map(x=>`<article class="brand-msg ${x.incoming?'':'outgoing'}"><header><strong>${x.incoming?esc(d.name||'Incoming enquiry'):'Your reviewed reply'}</strong><small>${esc(fmtDate(x.time))}</small></header><p>${esc(x.row.body)}</p>${x.incoming?'':`<p class="brand-muted">${esc(x.row.detail)}</p>${['failed','unknown'].includes(x.row.status)?'<div class="brand-actions">'+button('resolve-sent','I checked: it was sent','secondary','data-id="'+esc(x.row.id)+'"')+button('resolve-not-sent','I checked: it was not sent','secondary','data-id="'+esc(x.row.id)+'"')+'</div>':''}`}</article>`).join('')+
      `</section><section class="brand-panel"><h2>Campaign review</h2><p class="brand-muted">${esc(d.dismissed_at?'Review paused while removed':a.provider==='retail_filter'?'Not a campaign enquiry':a.is_campaign_request&&m.analysis_status==='manual'?'Campaign detected. Review the brief before replying':statusNames[m.analysis_status]||m.analysis_status)}. Extracted details are suggestions for you to confirm.</p>${m.analysis_error?`<div class="brand-note warning">${esc(m.analysis_error)}</div>`:''}${a.is_campaign_request===false&&['inbox','not_campaign'].includes(d.stage)?'<div class="brand-note">This message was classified as unrelated to a creator campaign. If it is a genuine enquiry, mark it as a brand enquiry to add it to your pipeline.</div>':''}<dl class="brand-evidence">${evidence.map(([k,v])=>`<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl>${(a.review_warnings||[]).map(w=>`<p class="brand-muted">${esc(w)}</p>`).join('')}${!d.dismissed_at&&['inbox','not_campaign'].includes(d.stage)?'<div class="brand-actions">'+button('mark-campaign','Mark as brand enquiry','primary')+(d.stage==='inbox'?button('not-campaign','Not a campaign'):'')+'</div>':''}${button('analyze','Review enquiry','secondary',d.dismissed_at?'disabled':'')}</section></div>
      <div><section class="brand-panel"><h2>Your reply</h2><p class="brand-muted">${d.channel==='whatsapp'?'Review your reply here, then copy it to your WhatsApp inbox.':detail.send_blocker?'Edit your reply here or save it for later.':'Preview saves your edits. Nothing sends until you approve.'}</p><div id="brand-kit-note">${paymentNote()}${!human&&draft?.media_kit_version?`${(generated&&budgetAdvice(a.personalization))||`<p class="brand-muted">${esc(kitNote)}</p>`}${draft.media_kit_version!==detail.media_kit.version?'<div class="brand-note warning">Your media kit has changed. Draft with your latest kit or write your own reply.</div>':''}`:''}</div>${detail.media_kit?.private_notes?`<details class="brand-note"><summary>Your private review notes</summary><p>${esc(detail.media_kit.private_notes)}</p></details>`:''}<label for="brand-draft">Your reply</label><textarea id="brand-draft" rows="9" ${d.dismissed_at?'disabled':''} maxlength="${d.channel==='instagram'?1000:10000}" placeholder="${human?'Write a manual response to their enquiry.':'Write your reply, or prepare a suggested reply.'}">${esc(human&&['local_qwen','suggested'].includes(draft?.source)?'':draft?.body||'')}</textarea>${human?'<label class="brand-note"><input id="brand-human-confirmed" type="checkbox"> I wrote this response to their unresolved enquiry. It is not an automated or promotional message.</label>':''}<p class="brand-muted">${d.channel==='instagram'?esc(detail.reply_window?.notice||'Send here within 24 hours of their latest message.'):d.channel==='whatsapp'?'Incoming enquiries are captured here. Sending through WhatsApp is not enabled.':d.channel==='email'?'Your response stays in the original email conversation.':'Copy your reply to the original conversation.'}</p>${detail.send_blocker&&(d.channel!=='whatsapp'||d.dismissed_at)?`<div class="brand-note warning">${esc(detail.send_blocker)}</div>`:''}<div class="brand-actions">${['instagram','email'].includes(d.channel)?button('preview','Preview reply','primary',detail.send_blocker?'disabled':''):''}${human?'':button('personalize','Draft with media kit','secondary',d.dismissed_at?'disabled':'')}${button('save-draft','Save for later','secondary',d.dismissed_at?'disabled':'')}${!human&&['instagram','whatsapp','manual'].includes(d.channel)?button('copy-draft','Copy reply',detail.send_blocker?'primary':'secondary',d.dismissed_at?'disabled':''):''}${!human&&['instagram','whatsapp','manual'].includes(d.channel)&&!d.dismissed_at?button('external-reply','I sent this reply'):''}${!human&&d.channel==='instagram'&&!d.dismissed_at?'<span id="brand-instagram-link"><button type="button" class="button secondary" disabled>Finding Instagram conversation…</button></span>':''}</div>${!human&&d.channel==='instagram'&&!d.dismissed_at?'<p id="brand-instagram-note" class="brand-muted" role="status">Looking up the sender on Instagram. Your reply stays here.</p>':''}<div id="brand-voice-note" class="brand-voice-note" role="status"></div></section>
      <section class="brand-panel"><h2>Deal details</h2><p class="brand-muted">Review the agreed terms, delivery dates, and payment records in this deal’s workspace.</p><div class="brand-actions"><button type="button" class="button secondary" data-deal-tab="overview" data-id="${esc(d.id)}">Deal overview</button><button type="button" class="button secondary" data-deal-tab="agreement" data-id="${esc(d.id)}">Review agreement</button></div></section></div></div>`;
    renderVoiceNote();
    loadInstagramConversation();
    schedulePoll();
  }
  async function loadInstagramConversation(){
    const link=q('brand-instagram-link'),note=q('brand-instagram-note'),id=detail?.deal.id;
    if(!link||!note||!id)return;
    link.innerHTML='<button type="button" class="button secondary" disabled>Finding Instagram conversation…</button>';
    note.textContent='Looking up the sender on Instagram. Your reply stays here.';
    try{
      const result=await api('/api/brands/'+encodeURIComponent(id)+'/instagram-conversation');
      if(q('brand-instagram-link')!==link)return;
      link.innerHTML=`<a class="button secondary" href="${esc(result.url)}" target="_blank" rel="noopener noreferrer" aria-describedby="brand-instagram-note">Open Instagram conversation</a>`;
      note.textContent=`Opens @${result.username} in the Instagram app. Use your @${result.account_username} account. Instagram does not support this link in its web inbox. Nothing sends automatically.`;
    }catch(error){
      if(q('brand-instagram-link')!==link)return;
      link.innerHTML=button('retry-instagram-link','Retry Instagram link');
      note.textContent=error.message+' Your reply stays here.';
    }
  }
  const voiceAccount=()=>detail.deal.channel==='email'&&detail.deal.account?{account:detail.deal.account}:{};
  const directName=()=>detail.deal.channel==='email'?'Gmail':'Instagram';
  function directChoice(v,manage=false){
    const d=v.direct;
    if(!d)return '';
    const name=directName();
    if(d.enabled)return manage?`<p>Direct ${name} replies · ${esc(d.account)}</p>${button('direct-stop','Stop and clear direct reply patterns')}`:'';
    if(!v.enabled||(!manage&&(!d.offered||detail.deal.dismissed_at)))return '';
    const scope=d.offered?'including up to 30 days of past replies':'for new replies';
    return `<div class="direct-choice"><strong>Include replies sent in ${name}?</strong>
      <p>JustCreate will read recent brand threads already on your board for ${esc(d.account)}, ${scope}. It saves writing patterns privately for your drafts. It won’t save copies of these replies or send anything.</p>
      <div class="brand-actions">${button('direct-allow','Allow style learning')}${manage?'':button('direct-skip','Not now')}</div></div>`;
  }
  function renderVoiceNote(){
    const v=detail?.reply_voice,el=q('brand-voice-note');if(!v||!el)return;
    const copy=!v.enabled?'Learning is paused. Your examples are kept.':
      v.direct?.enabled?(v.direct.failed?`Couldn’t check ${directName()} replies. We’ll try again shortly.`:`Learns from replies sent here and directly in ${directName()}.`):
      ['instagram','email'].includes(detail.deal.channel)
        ? 'Learns automatically when you send a reply you wrote or edited here.'
        : 'Copying a reply does not add a style example.';
    el.innerHTML=`<div><strong>Your reply style</strong><p>${esc(copy)}</p></div>${button('voice-manage','Manage style')}${directChoice(v)}`;
  }
  function showReplySuggestion(result,refreshed=false){
    q('brand-draft').value=result.draft_reply;suggestionKitVersion=result.media_kit_version;
    draftDirty=dirty=true;clearTimeout(poll);renderVoiceNote();
    const advice=budgetAdvice(result.personalization);
    if(advice){q('brand-kit-note').innerHTML=advice;return;}
    const hasRates=(result.personalization?.used||[]).some(value=>value.startsWith('rate: '));
    const includesPhone=result.personalization?.used?.includes('contact number');
    const wording=includesPhone?'Includes your phone from Billing details.':hasRates?(result.reply_voice?.applied?'Uses your saved commercials and reply style.':'Uses your saved commercials.'):result.reply_voice?.method==='example'?'Uses your saved wording for a similar enquiry.':result.reply_voice?.applied?'Uses your saved reply style.':'Uses your saved media kit.';
    const notes=result.personalization?.notes||[];
    q('brand-kit-note').innerHTML=`<p class="brand-muted">${esc(wording)}${refreshed?' Updated in the editor.':''}</p>`+
      (notes.length?`<details class="brand-muted"><summary>Draft notes</summary>${notes.map(n=>`<p>${esc(n)}</p>`).join('')}</details>`:'');
  }
  async function refreshGeneratedReply(){
    if(detail?.reply_window?.mode==='human_agent')return;
    const v=detail?.reply_voice,m=detail?.messages[0],draft=detail?.drafts.find(r=>r.message_id===m?.id),prior=m?.analysis?.reply_voice;
    if(view!=='brand-detail'||dirty||detail?.deal.dismissed_at||!detail.media_kit?.enabled||!detail.media_kit.version||draft?.source!=='local_qwen'||detail.sent.length)return;
    const kitChanged=draft.media_kit_version!==detail.media_kit.version,logicChanged=m.analysis?.drafting_revision!==detail.media_kit.drafting_revision;
    const voiceChanged=v?.enabled&&v.count&&(prior?.version!==v.version||prior?.wording_revision!==v.wording_revision);
    // A phone number may change independently of the media kit.
    const checkPhone=m.analysis?.personalization?.requested_contacts?.includes('phone');
    if(!kitChanged&&!logicChanged&&!voiceChanged&&!checkPhone)return;
    const id=selected,version=detail.deal.version,body=draft.body,wasBusy=busy;
    try{
      const result=await post('/api/brands/'+id+'/personalize',{message_id:m.id,version});
      if(view!=='brand-detail'||selected!==id||dirty||(!wasBusy&&busy)||detail.deal.version!==version||detail.drafts.find(r=>r.message_id===m.id)?.version!==draft.version||q('brand-draft').value!==body||q('brand-preview-dialog').open||q('brand-voice-dialog').open)return;
      if(result.draft_reply!==body)showReplySuggestion(result,true);
    }catch(error){if(selected===id&&view==='brand-detail'&&!dirty)q('brand-error').textContent='Your saved draft is still here. Use Draft with media kit to try refreshing your wording again.';}
  }
  function renderVoiceDialog(){
    const v=detail.reply_voice,channel=detail.deal.channel;
    const automatic=['instagram','email'].includes(channel);
    const draft=detail.drafts.find(r=>r.message_id===detail.messages[0].id);
    const explanation=automatic
      ? 'JustCreate automatically learns from past and new replies you write or edit and send here. Drafts, previews and unchanged suggestions are skipped.'
      : 'JustCreate cannot see what you send outside the app. You can add a reply you wrote as an example.';
    q('brand-voice-content').innerHTML=`
      <p class="brand-muted">${explanation} Similar enquiries can use your wording. Rates and contact details come from your current settings.</p>
      <p><strong>${esc(channelName[channel])} · ${v.count} ${v.count===1?'example':'examples'}</strong> · ${v.enabled?'Learning is on':'Learning is paused'}</p>
      ${directChoice(v,true)}
      ${v.traits.length?'<ol class="brand-voice-traits">'+v.traits.map(t=>'<li>'+esc(t)+'</li>').join('')+'</ol>':''}
      <div class="brand-actions">${button('voice-toggle',v.enabled?'Pause learning':'Resume learning')}
        ${!automatic&&v.enabled&&draft&&!draftDirty&&!detail.deal.dismissed_at?button('voice-learn','Add this reply as an example'):''}
      </div>
      <p class="brand-muted">Your workspace keeps up to 20 examples, grouped by channel. Pausing stops learning and using examples across all channels.</p>
      ${v.examples.map(e=>`<details class="brand-voice-example"><summary>${e.direct?esc(directName()+' · '+fmtDate(e.updated_at)):esc(brief(e.body,90))}</summary><pre>${esc(e.direct?e.traits.join('\n'):e.body)}</pre>${button('voice-forget','Forget this example','secondary',`data-id="${esc(e.draft_id)}"`)}</details>`).join('')}
      ${v.total?'<p class="brand-muted">Forgetting examples keeps your conversations and drafts.</p>'+button('voice-reset','Forget all style examples'):''}`;
  }
  async function updateVoice(result){detail.reply_voice=result;renderVoiceNote();if(q('brand-voice-dialog').open)renderVoiceDialog();}
  function schedulePoll(){clearTimeout(poll);if(!detail?.deal.dismissed_at&&['pending','processing','deferred'].includes(detail?.messages[0]?.analysis_status)){poll=setTimeout(async()=>{if(view!=='brand-detail'||dirty||busy||q('brand-preview-dialog').open||q('brand-voice-dialog').open)return;try{detail=await api('/api/brands/'+selected);renderDetail();await refreshGeneratedReply();}catch(e){failure(e);}},15000);}}
  async function saveDraft(){
    const m=detail.messages[0],old=detail.drafts.find(r=>r.message_id===m.id),text=q('brand-draft').value;
    if(old&&old.body===text&&!suggestionKitVersion&&!paymentContext&&!clearPaymentContext){draftDirty=false;dirty=dealDirty;return old;}
    const draft=await post('/api/brands/'+selected+'/draft',{message_id:m.id,version:old?.version||0,body:text,media_kit_version:suggestionKitVersion,payment_context:paymentContext,clear_payment_context:clearPaymentContext});
    detail.drafts=detail.drafts.filter(r=>r.message_id!==m.id).concat(draft);
    if(q('brand-draft').value!==text)throw new Error('Your reply changed while saving. Review your latest edits and try again.');
    suggestionKitVersion=0;paymentContext=null;clearPaymentContext=false;draftDirty=false;dirty=dealDirty;
    return draft;
  }
  function gmailCard(gmail){
    const boxes=gmail.mailboxes||[];
    const label=boxes.length?'Add Gmail account':gmail.configured?'Connect Gmail':'Set up Gmail';
    const rows=boxes.map(box=>{
      const address=esc(box.account);
      return `<li><div><strong>${address}</strong>
        ${box.error?`<p class="form-error">${esc(box.error)}</p>`:`<small>${box.last_sync?'Last synced '+esc(fmtDate(box.last_sync)):'Waiting for the first sync'}</small>`}</div>
        <div class="gmail-actions">
          ${box.error?button('gmail-connect','Reconnect','secondary',`data-id="${address}" aria-label="Reconnect ${address}"`):''}
          ${button('disconnect','Disconnect','secondary',`data-id="${address}" aria-label="Disconnect ${address}"`)}
        </div></li>`;
    }).join('');
    return `<section class="brand-panel gmail-panel"><div class="brand-connect-icon">✉</div><h2>Gmail</h2>
      <p>${boxes.length?'Replies use the address that received each enquiry.':'Connect a Gmail account to bring brand enquiries from the past seven days onto your board.'}</p>
      ${!boxes.length&&gmail.expected_account?`<strong>${esc(gmail.expected_account)}</strong>`:''}
      ${rows?`<ul class="gmail-mailboxes" aria-label="Connected Gmail accounts">${rows}</ul>`:''}
      ${gmail.error?`<p class="form-error" role="alert">${esc(gmail.error)}</p>`:''}
      ${gmail.consent_name?`<small>Google shows this connection as ${esc(gmail.consent_name)}.</small>`:''}
      <div class="brand-actions">${button('gmail-connect',label,'primary')}</div></section>`;
  }
  async function connections(){overview=await api('/api/brands');const c=overview.connections;
    q('view-brands-connections').innerHTML=header('Inbox connections','Connect the inboxes where brands find you. Drafts are prepared locally and reviewed by you before sending.',button('back','Brand deals'))+
      `<div class="brand-connect-grid"><section class="brand-panel"><div class="brand-connect-icon">◎</div><h2>Instagram DMs</h2><strong>${c.instagram.connected?'@'+esc(c.instagram.account):'Connect Instagram'}</strong><p>New text DMs use your existing Instagram connection. Comment keywords and follow buttons stay with your automations.</p><p class="brand-muted">${c.instagram.last_received?'Last captured '+esc(fmtDate(c.instagram.last_received)):'Listening for new enquiries. Existing inbox history is not imported.'}</p><div class="brand-actions">${button('instagram','Instagram connection')}</div></section>${gmailCard(c.gmail)}${window.whatsappConnectionCard(c.whatsapp||{state:'not_connected'})}<section class="brand-panel"><div class="brand-connect-icon">✳</div><h2>Draft assistant</h2><strong>${c.qwen.state==='paused'?'Classification paused':c.qwen.ready?'Ready on your Mac mini':'Local setup needed'}</strong><p>Finds campaign details and suggests a short reply. No paid AI API is used. The model unloads after each enquiry.</p><p class="brand-muted">${overview.classification_notice?esc(overview.classification_notice.replaceAll('Local Qwen', 'The draft assistant')):'Drafting waits when the Mac needs more resources.'} You can always review a conversation and write a reply yourself.</p><span class="brand-tag review">Review always required</span></section></div>
      ${window.whatsappSetupShell()}<details id="brand-oauth-setup" class="brand-panel brand-oauth-setup" ${!c.gmail.configured?'open':''}><summary>Google app setup</summary><p class="brand-muted">A one time setup for your JustCreate workspace. Enable the Gmail API in your Google Cloud project, create a Web application OAuth client, and add this exact redirect URI. For a testing app, add each Gmail address as a test user.</p><code>${esc(c.gmail.callback)}</code><p><a href="https://console.cloud.google.com/apis/credentials" target="_blank" rel="noopener noreferrer">Open Google Cloud credentials</a></p><form id="brand-gmail-form"><label for="brand-client-id">OAuth client ID</label><input id="brand-client-id" required autocomplete="off"><label for="brand-client-secret">OAuth client secret</label><input id="brand-client-secret" type="password" required autocomplete="off"><p class="brand-muted">Saved encrypted on the Mac. Do not paste secrets into chat.</p><button class="button primary" type="submit">Save Google setup</button></form></details>`;
  }
  function finishDetailChange(wasRemoved){
    dirty=dealDirty=draftDirty=false;
    if(!wasRemoved&&detail.deal.dismissed_at){
      lastRemoval=detail.deal;lastMove=null;clearTimeout(poll);
      go('brands');return;
    }
    renderDetail();
  }
  async function refreshAfterReply(){
    const wasRemoved=detail.deal.dismissed_at;
    detail=await api('/api/brands/'+selected);
    finishDetailChange(wasRemoved);
  }
  async function perform(action,id){
    if(action==='move-card'){
      const row=overview.deals.find(r=>r.id===id);if(!row)throw new Error('Refresh the board before moving this card.');showMoveDialog(row);return;
    }
    if(action==='cancel-move'){q('brand-move-dialog').close();return;}
    if(action==='confirm-move'){
      const next=q('brand-move-stage').value;
      if(!pendingMove||!pendingMove.allowed.includes(next))throw new Error('Choose the stage for this enquiry.');
      await moveCard(pendingMove.row,next);return;
    }
    if(action==='undo-move'){if(lastMove)await moveCard(lastMove.row,lastMove.previousStage,{undo:true});return;}
    if(['attention','waiting','pipeline','other','removed'].includes(action)){tab=action;lastRemoval=lastMove=null;stage=tab==='removed'?'all':'active';await loadOverview();return;}
    if(['dismiss','restore','undo-remove'].includes(action)){
      const removing=action==='dismiss',row=action==='undo-remove'?lastRemoval:view==='brand-detail'?detail.deal:(tab==='removed'?removedMessages:tab==='other'?otherMessages:overview.deals).find(r=>r.id===id);
      if(!row)throw new Error('Refresh the board before trying again.');
      if(dirty&&!confirm(`${removing?'Remove':'Restore'} this conversation and discard unsaved changes?`))return;
      const result=await post('/api/brands/'+row.id+(removing?'/dismiss':'/restore'),{version:row.version});
      lastRemoval=removing?result:null;dirty=dealDirty=draftDirty=false;clearTimeout(poll);
      if(view==='brand-detail')go('brands');else await loadOverview();
      toast(removing?'Removed from the board. You can restore it from Removed.':'Conversation restored.');return;
    }
    if(action==='voice-manage'){await updateVoice(await api('/api/reply-voice?channel='+encodeURIComponent(detail.deal.channel)+(voiceAccount().account?'&deal='+encodeURIComponent(detail.deal.id):'')));q('brand-voice-error').textContent='';renderVoiceDialog();q('brand-voice-dialog').showModal();return;}
    if(action==='voice-close'){q('brand-voice-dialog').close();schedulePoll();return;}
    if(['direct-allow','direct-skip','direct-stop'].includes(action)){
      const v=detail.reply_voice,enabled=action==='direct-allow',channel=detail.deal.channel;
      if(!v.direct||action==='direct-stop'&&!confirm('Stop checking '+directName()+' and remove its direct reply patterns? Your conversations will stay intact.'))return;
      const result=await post('/api/reply-voice/direct',{channel,...voiceAccount(),key:v.direct.key,version:v.version,enabled,confirmed:enabled});
      if(detail?.reply_voice!==v)return;
      await updateVoice(result);
      toast(enabled?'Direct reply learning is on.':action==='direct-stop'?'Direct reply patterns cleared.':'You can turn this on in Manage style.');
      return;
    }
    if(action==='voice-toggle'){await updateVoice(await post('/api/reply-voice/settings',{...voiceAccount(),channel:detail.deal.channel,version:detail.reply_voice.version,enabled:!detail.reply_voice.enabled}));return;}
    if(action==='voice-forget'||action==='voice-reset'){
      if(action==='voice-reset'&&!confirm('Forget all learned style examples across every channel? Your conversations and drafts will stay saved.'))return;
      await updateVoice(await post('/api/reply-voice/forget',{...voiceAccount(),channel:detail.deal.channel,version:detail.reply_voice.version,draft_id:action==='voice-reset'?'all':id}));toast('Style examples forgotten. Your drafts are kept.');return;
    }
    if(action==='voice-learn'){
      if(draftDirty)throw new Error('Save your edited reply first to learn from the latest wording.');
      const draft=detail.drafts.find(r=>r.message_id===detail.messages[0].id);if(!draft)throw new Error('Save a customized reply first.');
      await updateVoice(await post('/api/brands/drafts/'+draft.id+'/learn-tone',{version:draft.version}));toast('Your saved reply is now a style example.');return;
    }
    if(action==='open'){
      boardOrigin={id,top:window.scrollY,left:q('brand-results').querySelector('.brand-board')?.scrollLeft||0};
      internalNav=true;try{window.dealWorkspaceOpen(id);}finally{internalNav=false;}return;
    }
    if(action==='back-board'){
      // A campaign opened from Home or a reminder has no board position to return to.
      if(!boardOrigin){tab='attention';stage='active';channel='all';search='';}
      go('brands');return;
    }
    if(action==='back'){go('brands');return;}
    if(action==='connections'){go('brands-connections');return;}
    if(action==='media-kit'){go('media-kit');return;}
    if(action==='refresh-payment'){await draftPaymentFollowup();return;}
    if(action==='new-reply'){if(!confirm('Clear this payment follow up and write a different reply?'))return;paymentContext=null;clearPaymentContext=true;suggestionKitVersion=0;q('brand-draft').value='';q('brand-kit-note').innerHTML='';draftDirty=dirty=true;return;}
    if(action==='personalize'){if(paymentReply())throw new Error('Choose Write another reply before drafting with your media kit.');if(draftDirty&&!confirm('Replace your unsaved reply text with a draft using your saved wording and media kit?'))return;const result=await post('/api/brands/'+selected+'/personalize',{message_id:detail.messages[0].id,version:detail.deal.version});showReplySuggestion(result);toast('Reply ready to review.');return;}
    if(action==='instagram'){go('connection');return;}
    if(action==='retry-instagram-link'){await loadInstagramConversation();return;}
    if(action==='import'){q('brand-import-form').reset();q('brand-import-error').textContent='';q('brand-import-dialog').showModal();return;}
    if(action==='cancel-import'){q('brand-import-dialog').close();return;}
    if(action==='cancel-preview'){q('brand-preview-dialog').close();preview=null;return;}
    if(action==='refresh'){await loadOverview();return;}
    if(action==='reload'){if(dirty&&!confirm('Reload and discard unsaved changes?'))return;await openDeal(selected);return;}
    if(action==='mark-campaign'||action==='not-campaign'){
      await saveDraftIfPresent();
      detail=await api('/api/brands/'+selected,{method:'PATCH',body:JSON.stringify({...detail.deal,stage:action==='mark-campaign'?'new':'not_campaign'})});
      dirty=dealDirty=draftDirty=false;
      if(action==='not-campaign'){go('brands');toast('Moved to Other messages.');}else{renderDetail();toast('Added to your pipeline.');}
      return;
    }
    if(action==='analyze'){await post('/api/brands/'+selected+'/analyze');toast('The assistant will review this enquiry. Existing edits are kept.');detail=await api('/api/brands/'+selected);if(!dirty)renderDetail();return;}
    if(action==='copy-draft'){if(paymentReply()){const draft=await saveDraft();await post('/api/deal-workspace/'+selected+'/payment-follow-up/check',{draft_id:draft.id,draft_version:draft.version});if(!confirm('Review this payment follow up before copying it to your inbox:\n\n'+q('brand-draft').value))return;}const value=q('brand-draft').value.trim();if(!value)throw new Error('Write or generate a reply first.');try{await navigator.clipboard.writeText(value);}catch{q('brand-draft').focus();q('brand-draft').select();throw new Error('Clipboard access is unavailable. Your reply is selected so you can copy it manually.');}const inbox=detail.deal.channel==='instagram'?'Instagram inbox':detail.deal.channel==='whatsapp'?'WhatsApp inbox':'original conversation';toast('Reply copied. Check the account and recipient in your '+inbox+' before sending.');return;}
    if(action==='external-reply'){
      const draft=await saveDraft();
      if(!confirm('Did you send this exact reply in the original inbox? This records your check and does not send a message.'))return;
      await post('/api/deal-workspace/'+selected+'/external-reply',{confirmed:true,deal_version:detail.deal.version,draft_id:draft.id,draft_version:draft.version});
      await refreshAfterReply();toast('Reply recorded. The deal is waiting for the brand.');return;
    }
    if(action==='save-draft'){await saveDraft();toast('Draft saved. Nothing was sent.');return;}
    if(action==='preview'){if(detail.reply_window?.mode==='human_agent'&&!q('brand-human-confirmed')?.checked)throw new Error('Confirm that you wrote this manual response before previewing.');if(dealDirty)throw new Error('Save your partnership changes before previewing the reply.');const draft=await saveDraft();preview=await post('/api/brands/drafts/'+draft.id+'/preview',{version:draft.version,human_confirmed:q('brand-human-confirmed')?.checked===true});if(draftDirty){preview=null;throw new Error('Your reply changed. Preview your latest edits.');}q('brand-preview-content').innerHTML=`<p class="brand-preview-address"><strong>To:</strong> ${esc(preview.recipient)}${preview.recipient!==preview.recipient_address?' ('+esc(preview.recipient_address)+')':''}</p>${preview.channel==='email'?`<p class="brand-preview-address"><strong>From:</strong> ${esc(preview.account)}</p>`:`<p><strong>Via:</strong> ${esc(channelName[preview.channel])}</p>`}${preview.subject?'<p><strong>Subject:</strong> '+esc(preview.subject)+'</p>':''}${preview.reply_mode==='human_agent'?'<p class="brand-note">Manual Human Agent reply. This responds to their unresolved enquiry within seven days of their latest message.</p>':''}<pre>${esc(preview.body)}</pre>${preview.remove_on_send==null?'':`<label class="brand-pass-option"><input id="brand-pass" type="checkbox" ${preview.remove_on_send?'checked':''}>Remove this campaign from the board after sending</label>`}<p class="brand-muted">${preview.sandbox?'This sandbox will simulate sending.':'This sends one reply to the conversation shown above.'}</p>`;q('brand-send-error').textContent='';q('brand-preview-dialog').showModal();return;}
    if(action==='send'){if(!preview)return;const result=await post('/api/brands/send',{confirmed:true,review_token:preview.review_token,remove_on_send:q('brand-pass')?.checked});q('brand-preview-dialog').close();preview=null;toast(result.detail,result.status==='failed'||result.status==='unknown');await refreshAfterReply();return;}
    if(action==='resolve-sent'||action==='resolve-not-sent'){
      if(dirty)throw new Error('Save your changes before recording the send result.');
      const sent=action==='resolve-sent',remove=sent&&detail.sent.find(row=>row.id===id)?.remove_on_send;
      if(!confirm('Have you checked the original inbox and confirmed this result? This records your check and does not send a message.'+(remove?' This campaign will move to Removed.':'')))return;
      await post('/api/brands/outbox/'+id+'/resolve',{confirmed:true,outcome:sent?'sent':'not_sent'});
      await refreshAfterReply();return;
    }
    if(action==='gmail-connect'){if(!overview.connections.gmail.configured){q('brand-oauth-setup').open=true;q('brand-oauth-setup').scrollIntoView({behavior:'smooth'});return;}if(window.whatsappCanLeave&&!window.whatsappCanLeave())return;
      const result=await post('/api/brands/gmail/connect',id?{account:id}:{});
      location.assign(result.url);return;}
    if(action==='disconnect'){
      if(!id||!confirm(`Disconnect ${id}? Sync and sending will stop for this address. Its direct reply patterns will be cleared. Saved enquiries and drafts will stay.`))return;
      if(window.whatsappCanLeave&&!window.whatsappCanLeave())return;
      await post('/api/brands/gmail/disconnect',{account:id});
      await connections();toast('Disconnected '+id);return;
    }
  }
  document.addEventListener('click',async e=>{const b=e.target.closest('[data-brand]');if(!b||busy)return;const action=b.dataset.brand;if(action==='open'&&Date.now()<ignoreCardClickUntil)return;try{controls(true);await perform(action,b.dataset.id);}catch(err){const el=q('brand-move-dialog').open?q('brand-move-error'):q('brand-voice-dialog').open?q('brand-voice-error'):q('brand-preview-dialog').open?q('brand-send-error'):q('brand-error');if(el)el.textContent=err.message;failure(err);}finally{controls(false);if(q('brand-voice-dialog').open)renderVoiceDialog();if(detail?.send_blocker&&view==='brand-detail'){const p=q('view-brand-detail').querySelector('[data-brand="preview"]');if(p)p.disabled=true;}}});
  document.addEventListener('input',e=>{if(e.target.id==='brand-search'){search=e.target.value;results();}else if(e.target.closest('#brand-deal-form')||e.target.id==='brand-draft'){if(e.target.id==='brand-draft'){draftDirty=true;if(q('brand-human-confirmed'))q('brand-human-confirmed').checked=false;}else dealDirty=true;dirty=dealDirty||draftDirty;clearTimeout(poll);}});
  document.addEventListener('change',e=>{if(e.target.id==='brand-channel'){channel=e.target.value;results();}if(e.target.id==='brand-stage'){stage=e.target.value;results();}});
  document.addEventListener('submit',async e=>{
    if(!['brand-deal-form','brand-import-form','brand-gmail-form'].includes(e.target.id))return;e.preventDefault();if(busy)return;
    try{controls(true);
      if(e.target.id==='brand-deal-form'){const payload=Object.fromEntries(new FormData(e.target));payload.version=detail.deal.version;payload.subject=detail.deal.subject;await saveDraftIfPresent();const wasRemoved=detail.deal.dismissed_at;detail=await api('/api/brands/'+selected,{method:'PATCH',body:JSON.stringify(payload)});finishDetailChange(wasRemoved);toast('Partnership saved.');}
      if(e.target.id==='brand-import-form'){const result=await post('/api/brands/manual',{name:q('brand-import-name').value,subject:q('brand-import-subject').value,body:q('brand-import-body').value});q('brand-import-dialog').close();internalNav=true;try{window.dealWorkspaceOpen(result.id);}finally{internalNav=false;}}
      if(e.target.id==='brand-gmail-form'){await post('/api/brands/gmail/configure',{client_id:q('brand-client-id').value.trim(),client_secret:q('brand-client-secret').value.trim()});q('brand-client-secret').value='';await connections();toast('Google setup saved. You can connect Gmail now.');}
    }catch(err){q('brand-import-error').textContent=err.message;failure(err);}finally{controls(false);}
  });
  async function saveDraftIfPresent(){if(q('brand-draft')?.value.trim())await saveDraft();}
  document.querySelector('main').insertAdjacentHTML('beforeend','<section id="view-brands" class="view brand-view" hidden></section><section id="view-brand-detail" class="view brand-view" hidden></section><section id="view-brands-connections" class="view brand-view" hidden></section>');
  document.body.insertAdjacentHTML('beforeend',`<dialog id="brand-import-dialog" class="brand-dialog" aria-labelledby="brand-import-title"><form id="brand-import-form"><p class="eyebrow">NEW ENQUIRY</p><h2 id="brand-import-title">Add an enquiry.</h2><p class="brand-muted">Paste a campaign request to extract its details and draft a reply locally. Imported notes do not send messages.</p><label for="brand-import-name">Contact name</label><input id="brand-import-name" maxlength="200"><label for="brand-import-subject">Campaign or subject</label><input id="brand-import-subject" maxlength="500"><label for="brand-import-body">Their message</label><textarea id="brand-import-body" rows="7" maxlength="20000" required></textarea><p id="brand-import-error" class="form-error" role="alert"></p><div class="brand-actions">${button('cancel-import','Cancel')}<button class="button primary" type="submit">Save enquiry</button></div></form></dialog><dialog id="brand-preview-dialog" class="brand-dialog" aria-labelledby="brand-preview-title"><p class="eyebrow">ONE LAST LOOK</p><h2 id="brand-preview-title">Ready to send?</h2><div id="brand-preview-content"></div><p id="brand-send-error" class="form-error" role="alert"></p><div class="brand-actions">${button('cancel-preview','Keep editing')}${button('send','Approve and send','primary')}</div></dialog>`);
  document.body.insertAdjacentHTML('beforeend',`<dialog id="brand-voice-dialog" class="brand-dialog" aria-labelledby="brand-voice-title"><p class="eyebrow">REPLY PREFERENCES</p><h2 id="brand-voice-title">Your reply style</h2><div id="brand-voice-content"></div><p id="brand-voice-error" class="form-error" role="alert"></p><div class="brand-actions">${button('voice-close','Done','primary')}</div></dialog>`);
  document.body.insertAdjacentHTML('beforeend',`<dialog id="brand-move-dialog" class="brand-dialog brand-move-dialog" aria-labelledby="brand-move-title"><p class="eyebrow">THE NEXT STEP</p><h2 id="brand-move-title">Move enquiry</h2><p id="brand-move-description"></p><label for="brand-move-stage">New stage</label><select id="brand-move-stage"></select><p class="brand-muted">This updates the deal stage. Payment records and campaign dates stay as saved.</p><p id="brand-move-error" class="form-error" role="alert"></p><div class="brand-actions">${button('cancel-move','Cancel')}${button('confirm-move','Move card','primary')}</div></dialog>`);
  q('brand-move-dialog').addEventListener('cancel',event=>{if(busy)event.preventDefault();});
  q('brand-move-dialog').addEventListener('close',()=>{const id=pendingMove?.row.id;pendingMove=null;if(id)focusCard(id);});
  window.addEventListener('replylane:view',async e=>{
    clearDrag();clearTimeout(poll);
    if(!['brands','brand-detail','business-deal'].includes(e.detail))boardOrigin=null;
    if(!['brands','brand-detail','brands-connections'].includes(e.detail))return;
    q('breadcrumb-current').textContent={'brands':'Brand deals','brand-detail':'Deal workspace','brands-connections':'Inbox connections'}[e.detail];document.querySelectorAll('.nav-item').forEach(el=>el.classList.toggle('active',el.dataset.view===(e.detail==='brands-connections'?'settings':'brands')));try{if(e.detail==='brands')await loadOverview();else if(e.detail==='brands-connections')await connections();else {if(!overview)overview=await api('/api/brands');if(!detail&&selected)detail=await api('/api/brands/'+encodeURIComponent(selected));if(!dirty)renderDetail();}}catch(err){failure(err);}});
  setInterval(refreshStatus,15000);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)refreshStatus();});
})();
