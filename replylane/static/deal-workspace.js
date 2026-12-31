/* One record, with focused views for the next step of a brand deal. */
(() => {
  const q = id => document.getElementById(id);
  const stages = {inbox:'Needs a look',new:'New enquiry',negotiating:'In conversation',confirmed:'Confirmed',content_due:'Content due',posted:'Posted',payment_pending:'Payment pending',paid:'Paid',declined:'Declined',archived:'Archived',not_campaign:'Not a campaign'};
  const channels = {instagram:'Instagram',email:'Email',whatsapp:'WhatsApp',manual:'Added enquiry',invoice:'Invoice'};
  const money = (value,currency='INR') => { try { return new Intl.NumberFormat('en-IN',{style:'currency',currency,maximumFractionDigits:2}).format(value); } catch { return currency+' '+value; } };
  const name = d => d.brand || d.subject || d.name || 'New enquiry';
  const tabButton = (id,section,label,active=false) => `<button type="button" data-deal-tab="${section}" data-id="${esc(id)}" class="${active?'selected':''}" ${active?'aria-current="page"':''}>${label}</button>`;
  const action = (id,section,label,primary=false) => `<button type="button" class="button ${primary?'primary':'secondary'}" data-deal-tab="${section}" data-id="${esc(id)}">${label}</button>`;
  const field = (key,label,value='',type='text',extra='') => `<label for="deal-${key}">${label}</label><input id="deal-${key}" name="${key}" type="${type}" value="${esc(value)}" ${extra}>`;
  const area = (key,label,value='',extra='') => `<label for="deal-${key}">${label}</label><textarea id="deal-${key}" name="${key}" rows="3" ${extra}>${esc(value)}</textarea>`;
  const dirtyForms=new Set();
  let selected='', section='overview', current=null, queue=null, dirty=false, busy=false, epoch=0;
  try { selected=sessionStorage.getItem('justcreate.currentDeal')||''; } catch {}

  window.dealWorkspaceHeader = (d,active,actions='',payment=null) => {
    try { sessionStorage.setItem('justcreate.currentDeal',d.id); } catch {}
    return window.brandDealHeading(name(d),'Keep the conversation, agreement, delivery, and payments together.',actions)+
      `<div class="deal-status"><span>${esc(channels[d.channel]||'Campaign')}</span><span>Work: ${esc(stages[d.stage]||d.stage)}</span>${payment?`<span>Payment: ${esc(payment.source==='manual'&&payment.status==='not_agreed'?'Not tracked':payment.label)}${payment.overdue?' · Overdue':''}</span>`:''}</div>`+
      `<nav class="section-tabs deal-tabs" aria-label="Deal workspace">${[['overview','Overview'],['conversation','Conversation'],['agreement','Agreement'],['script','Reel script'],['plan','Delivery & payments']].map(([key,label])=>tabButton(d.id,key,label,active===key)).join('')}</nav>`;
  };

  window.renderDealAttention = (data,mode,search,channel) => {
    const all=mode==='waiting'?data.waiting:data.items;
    const rows=all.filter(r=>(channel==='all'||r.channel===channel||(r.channel==='email'&&channel==='email:'+r.account))&&[r.name,r.channel,r.account,...(r.reasons||[]).map(n=>n.label+' '+n.detail)].join(' ').toLowerCase().includes(search.toLowerCase()));
    if(!rows.length) {
      if(search||channel!=='all')return '<div class="brand-empty"><h2>No matching deals</h2><p>Try another search or choose all channels.</p></div>';
      if(mode==='waiting')return '<div class="brand-empty"><h2>No replies or approvals pending</h2><p>Deals waiting for a brand response appear here after a confirmed reply.</p></div>';
      if(!data.counts.active&&!data.items.length)return '<div class="brand-empty deal-start"><h2>Start with your first enquiry</h2><p>Connect the inbox where brands reach you, or paste an enquiry to review it here.</p><div class="brand-actions"><button class="button primary" data-brand="connections">Connect an inbox</button><button class="button secondary" data-brand="import">Add an enquiry</button></div></div>';
      return '<div class="brand-empty"><h2>You’re up to date</h2><p>No replies, agreement reviews, or upcoming deadlines need attention. Your deals are still in the pipeline.</p><button class="button secondary" data-brand="pipeline">View pipeline</button></div>';
    }
    return `<div class="attention-list">${rows.map(r=>{
      const next=r.reasons[0], waiting=mode==='waiting';
      const button=waiting?action(r.deal_id,'overview','View deal'):next.target==='invoice'?`<button class="button primary" data-deal-invoice="${esc(next.invoice_id)}">${esc(next.action)}</button>`:action(r.deal_id,next.target,next.action,true);
      return `<article class="attention-row"><div class="attention-content"><div class="attention-meta"><span>${esc(channels[r.channel]||r.channel)}</span>${r.account?`<span class="gmail-address">${esc(r.account)}</span>`:''}${!waiting&&next.phase?`<span class="attention-phase ${esc(next.phase)}">${next.phase==='overdue'?'Overdue':next.phase==='today'?'Due today':'Upcoming'} · ${esc(next.due)}</span>`:''}</div><h2>${r.deal_id?`<button class="attention-name" data-deal-tab="overview" data-id="${esc(r.deal_id)}">${esc(r.name)}</button>`:esc(r.name)}</h2><p class="attention-reason">${esc(waiting?r.waiting_reason:next.label)}</p><p class="brand-muted">${esc(waiting?r.follow_up?'Follow up '+r.follow_up:'No follow up date set':next.detail)}</p>${r.reasons.length>1?`<div class="attention-additional">${r.reasons.slice(1).map(reason=>`<span>${esc(reason.label)}${reason.due?' · '+esc(reason.due):''}</span>`).join('')}</div>`:''}</div><div class="attention-action">${button}${r.value?`<span class="brand-muted">${esc(money(r.value,r.currency))}</span>`:''}</div></article>`;
    }).join('')}</div>`;
  };

  window.dealWorkspaceCanLeave = next => {
    if(view!=='deal-workspace'||next===view)return true;
    if(busy){toast('Wait for this save to finish.');return false;}
    if(dirty&&!confirm('Leave without saving your deal changes?'))return false;
    dirty=false;dirtyForms.clear();return true;
  };
  window.addEventListener('beforeunload',e=>{if(dirty){e.preventDefault();e.returnValue='';}});
  window.dealWorkspaceOpen = (id,tab='overview') => {
    if(busy)return false;
    if(view==='deal-workspace'&&dirty&&!confirm('Leave without saving your deal changes?'))return false;
    const previous={selected,section}; selected=id;section=tab==='agreement'?'agreement':'overview';
    if(navigate('deal-workspace')===false){selected=previous.selected;section=previous.section;return false;}
    dirty=false;dirtyForms.clear();return true;
  };
  function error(message){const el=q('deal-workspace-error');if(el)el.textContent=message;toast(message,true);}
  function setBusy(value){busy=value;q('view-deal-workspace').querySelectorAll('button,input,textarea,select').forEach(el=>el.disabled=value);}
  function notes(d){
    return `<details class="brand-panel deal-extra"><summary>Contact, stage, and private notes</summary><form id="deal-details-form">${field('name','Contact name',d.name,'text','maxlength="200"')}<label for="deal-stage">Deal stage</label><select id="deal-stage" name="stage">${Object.entries(stages).map(([v,label])=>`<option value="${v}" ${v===d.stage?'selected':''}>${label}</option>`).join('')}</select>${current.payment_summary.source==='manual'?`<label for="deal-payment">Manual payment status</label><select id="deal-payment" name="payment">${Object.entries({not_agreed:'Not agreed',unpaid:'Unpaid',part_paid:'Partly paid',paid:'Paid'}).map(([v,label])=>`<option value="${v}" ${v===d.payment?'selected':''}>${label}</option>`).join('')}</select>`:''}${area('notes','Private notes',d.notes,'maxlength="5000"')}<p class="brand-muted">Confirm commercial terms in Agreement. Changing the stage does not confirm an agreement or record a payment.</p><button type="submit" class="button secondary">Save details</button></form></details>`;
  }
  function renderOverview(){
    const d=current.deal,p=current.plan,a=current.agreement;
    const item=queue?.items.find(r=>r.deal_id===d.id),waiting=queue?.waiting.find(r=>r.deal_id===d.id),next=item?.reasons[0];
    let nextButton=action(d.id,'conversation','Open conversation',true),nextTitle=waiting?.waiting_reason||'Review the conversation',nextCopy='Read the latest message and decide how to respond.';
    if(next){nextTitle=next.label;nextCopy=next.detail||(next.due?'Due '+next.due:'Review the latest details.');nextButton=next.target==='invoice'?`<button class="button primary" data-deal-invoice="${esc(next.invoice_id)}">${esc(next.action)}</button>`:action(d.id,next.target,next.action,true);}
    else if(waiting){nextCopy=d.follow_up?'Your next follow up is '+d.follow_up+'.':'Choose a follow up date below to bring this deal back when it is time.';}
    else if(a.status==='confirmed'){nextTitle='Your agreement is confirmed';nextCopy='Track the next submission, approval, or publication in your campaign plan.';nextButton=action(d.id,'plan','Review delivery',true);}
    const termRows=[['Fee',d.value?money(d.value,d.currency):'Not set'],['Deliverables',d.deliverables||'Not set'],['Usage rights',a.terms.usage_rights||'Not set'],['Payment terms',a.terms.payment_terms||'Not set']];
    return `<section class="deal-next"><div><p class="eyebrow">${waiting&&!next?'Waiting on brand':'Your next step'}</p><h2>${esc(nextTitle)}</h2><p>${esc(nextCopy)}</p></div>${nextButton}</section>`+
      `<div class="deal-overview-grid"><div><section class="brand-panel"><div class="deal-panel-heading"><h2>Agreement</h2><span class="deal-agreement-status ${a.status}">${a.status==='confirmed'?'Confirmed':a.status==='needs_review'?'Changes to review':'Not confirmed'}</span></div><dl class="deal-facts">${termRows.map(([k,v])=>`<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl>${action(d.id,'agreement',a.status==='confirmed'?'Review agreed terms':'Review agreement')}</section>`+
      `<section class="brand-panel"><h2>Latest message</h2>${current.latest_message?`<p class="deal-message">${esc(current.latest_message.body.slice(0,550))}${current.latest_message.body.length>550?'…':''}</p>`:'<p>No messages yet.</p>'}${action(d.id,'conversation','Open conversation')}</section>${notes(d)}</div>`+
      `<div><section class="brand-panel"><h2>Delivery</h2><ol class="deal-milestones"><li><strong>Submit content</strong><span>${p.submitted_on?'Submitted '+esc(p.submitted_on):esc(p.submission_due||d.deadline||'Date to agree')}</span></li><li><strong>Brand approval</strong><span>${esc({not_required:'Not required',pending:'Awaiting approval',submitted:'Submitted for approval',changes:'Changes requested',approved:'Approved'}[p.approval_status])}</span></li><li><strong>Publish</strong><span>${p.published_on?'Published '+esc(p.published_on):esc(p.publication_due||'Date to agree')}</span></li></ol>${action(d.id,'plan','Manage delivery')}</section><section class="brand-panel"><h2>Reel script</h2><p class="brand-muted">Review the creative brief, write and refine your script, then save versions for one Reel in this deal.</p>${action(d.id,'script','Open Reel script')}</section>`+
      `<section class="brand-panel"><h2>Payments</h2>${paymentSummaryHtml(current.payment_summary)}${current.invoices.length?`<div class="brand-actions">${current.invoices.map(i=>`<button class="button secondary" data-deal-invoice="${esc(i.id)}">${esc(i.number||'Draft invoice')}</button>`).join('')}</div>`:''}${paymentActions()}${action(d.id,'plan','Manage linked invoices')}</section>`+
      `<section class="brand-panel"><h2>Follow up</h2><form id="deal-followup-form">${field('follow_up','Next follow up date',d.follow_up,'date')}<p class="brand-muted">This date brings the deal back to Needs attention. Leave it empty to clear the reminder.</p><button class="button secondary" type="submit">Save follow up</button></form></section></div></div>`;
  }
  function paymentActions(){
    const d=current.deal,a=current.agreement,p=current.plan;
    const active=current.invoices.some(i=>['draft','issued','sent'].includes(i.state));
    const canInvoice=a.status==='confirmed'&&!active&&!d.dismissed_at&&!['paid','declined','archived','not_campaign'].includes(d.stage)&&d.currency==='INR';
    const outstanding=current.payment_summary.balance>0;
    return `<div class="deal-payment-actions">${canInvoice?`<p class="brand-muted">Create a linked draft for the full agreed fee using your saved agency and GST settings. Review the legal billing name, address, amount, dates and taxes before generating. Advance or staged invoices can be created and linked separately.</p>${Number(p.gst_rate)>0?`<label for="deal-invoice-tax">GST treatment at ${esc(p.gst_rate)}%</label><select id="deal-invoice-tax"><option value="">Choose GST treatment</option value="igst">IGST</option><option value="cgst_sgst">CGST and SGST</option></select>`:''}<button class="button primary" data-deal-action="create-invoice">Create invoice from agreement</button>`:!active&&a.status!=='confirmed'?'<p class="brand-muted">Confirm the agreement to create its invoice.</p>':''}${outstanding&&!d.dismissed_at?'<p class="brand-muted">Payment follow ups use the outstanding balance after recorded payments and withholding. Share the invoice and mark it as sent first.</p><button class="button secondary" data-deal-action="payment-follow-up">Draft payment follow up</button>':''}</div>`;
  }
  function renderAgreement(){
    const d=current.deal,a=current.agreement,t=a.terms,closed=d.dismissed_at||['paid','declined','archived','not_campaign'].includes(d.stage);
    return `<div class="deal-agreement-grid"><form id="deal-agreement-form" class="brand-panel"><h2>${a.status==='confirmed'?'Review agreed terms':'Confirm the agreement'}</h2><p class="brand-muted">Check these details against the conversation. Confirmation records your agreement here and updates the campaign plan.</p>${a.status==='needs_review'?'<p class="brand-note warning">Campaign details changed after the last confirmation. Review and confirm the current terms.</p>':''}${a.confirmed_at?`<p class="brand-muted">Last confirmed ${esc(new Date(a.confirmed_at*1000).toLocaleString())} · Revision ${a.version}</p>`:''}<fieldset ${closed?'disabled':''}><legend class="sr-only">Agreement details</legend>${field('brand','Brand',t.brand,'text','maxlength="200" required')}<div class="brand-fields"><div>${field('value','Agreed fee',t.value,'number','min="0" max="999999999" step="0.01" required')}</div><div>${field('currency','Currency',t.currency,'text','maxlength="3" pattern="[A-Za-z]{3}" required')}</div></div>${area('deliverables','Agreed deliverables',t.deliverables,'maxlength="2000" required placeholder="For example, one Reel and two Stories"')}${area('usage_rights','Agreed usage rights',t.usage_rights,'maxlength="2000" required placeholder="Record the agreed platforms, duration, and any paid usage"')}<div class="brand-fields"><div>${field('submission_due','Content submission date',t.submission_due,'date')}</div><div>${field('publication_due','Publication date',t.publication_due,'date')}</div></div><p class="brand-muted">Leave dates empty if they have not been agreed yet.</p>${area('payment_terms','Agreed payment terms',t.payment_terms,'maxlength="2000" required placeholder="Record the agreed advance, balance, and payment timing"')}${field('payment_due','Expected payment date',t.payment_due,'date')}<p class="brand-muted">Once an invoice is issued, its due date and recorded payments drive the payment reminder.</p><label class="deal-confirm"><input type="checkbox" name="confirmed" required><span>I checked the conversation and these terms were agreed with the brand.</span></label><div class="deal-agreement-save"><button class="button primary" type="submit">${a.version?'Confirm updated agreement':'Confirm agreement'}</button><span class="brand-muted">Records the terms. No message is sent.</span></div></fieldset>${closed?'<p class="brand-note">Restore this deal to an active stage before confirming its agreement.</p>':''}</form>`+
      `<aside><section class="brand-panel"><h2>Source conversation</h2><p class="brand-muted">Use the original messages to check the fee, scope, rights, and timing.</p>${current.latest_message?`<div class="deal-source">${esc(current.latest_message.body)}</div>`:'<p>No source message available.</p>'}${action(d.id,'conversation','View full conversation')}</section>${a.confirmed_terms?`<details class="brand-panel"><summary>Previously confirmed terms</summary><dl class="deal-facts">${Object.entries({brand:'Brand',value:'Fee',currency:'Currency',deliverables:'Deliverables',usage_rights:'Usage rights',submission_due:'Submission',publication_due:'Publication',payment_terms:'Payment terms',payment_due:'Payment date'}).map(([key,label])=>`<div><dt>${label}</dt><dd>${esc(a.confirmed_terms[key]||'Not set')}</dd></div>`).join('')}</dl></details>`:''}</aside></div>`;
  }
  function render(){
    const d=current.deal;
    q('view-deal-workspace').innerHTML=window.dealWorkspaceHeader(d,section,`<button class="button secondary" data-deal-action="reload">Refresh deal</button>`,current.payment_summary)+
      (d.dismissed_at?'<p class="brand-note">This deal is removed. Open its conversation to restore it.</p>':'')+
      `<p id="deal-workspace-error" class="form-error" role="alert"></p>`+(section==='agreement'?renderAgreement():renderOverview());
  }
  async function load(){
    const token=++epoch,id=selected;
    q('view-deal-workspace').innerHTML='<p class="brand-loading" role="status">Loading this deal…</p>';
    try{
      const [record,attention]=await Promise.all([api('/api/deal-workspace/'+encodeURIComponent(id)),api('/api/deal-workspace/attention')]);
      if(token!==epoch||view!=='deal-workspace'||selected!==id)return;
      current=record;queue=attention;dirty=false;dirtyForms.clear();render();
    }catch(e){if(token===epoch&&view==='deal-workspace'){q('view-deal-workspace').innerHTML=`<p class="form-error" role="alert">${esc(e.message)}</p><div class="brand-actions"><button class="button secondary" data-view="brands">Back to deals</button><button class="button secondary" data-deal-action="reload">Try again</button></div>`;}}
  }
  document.addEventListener('click',async event=>{
    const tab=event.target.closest('[data-deal-tab]'),invoice=event.target.closest('[data-deal-invoice]'),command=event.target.closest('[data-deal-action]');
    if((!tab&&!invoice&&!command)||busy)return;
    try{
      if(tab){const id=tab.dataset.id,target=tab.dataset.dealTab;if(target==='conversation')await window.brandOpenDeal(id);else if(target==='plan')await window.businessOpenDeal(id);else if(target==='script')window.reelOpenDeal(id);else window.dealWorkspaceOpen(id,target);}
      if(invoice){if(window.dealWorkspaceCanLeave('invoice-editor')&&window.businessCanLeave('invoice-editor')&&window.brandCanLeave('invoice-editor'))await window.invoiceOpen(invoice.dataset.dealInvoice);}
      if(command?.dataset.dealAction==='create-invoice'){
        if(dirty)throw new Error('Save your deal changes before creating an invoice.');
        const taxMode=q('deal-invoice-tax')?.value|| (Number(current.plan.gst_rate)>0?'':'none');
        if(!taxMode)throw new Error('Choose IGST or CGST and SGST before creating the draft.');
        let result;
        try{setBusy(true);result=await api('/api/deal-workspace/'+current.deal.id+'/invoice',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({agreement_version:current.agreement.version,deal_version:current.deal.version,plan_version:current.version,message_id:current.latest_message?.id,tax_mode:taxMode})});}finally{setBusy(false);}
        await window.invoiceOpen(result.invoice.id);toast('Invoice draft linked to this deal. Review its billing details before generating.');
      }
      if(command?.dataset.dealAction==='payment-follow-up')await window.brandOpenPaymentFollowup(current.deal.id);
      if(command?.dataset.dealAction==='reload'){if(dirty&&!confirm('Reload and discard unsaved deal changes?'))return;await load();}
    }catch(e){error(e.message);}
  });
  document.addEventListener('input',e=>{const form=e.target.closest('#view-deal-workspace form');if(form){dirty=true;dirtyForms.add(form.id);}});
  document.addEventListener('change',e=>{const form=e.target.closest('#view-deal-workspace form');if(form){dirty=true;dirtyForms.add(form.id);}});
  document.addEventListener('submit',async e=>{
    if(!['deal-agreement-form','deal-followup-form','deal-details-form'].includes(e.target.id))return;
    e.preventDefault();if(busy)return;
    const form=new FormData(e.target),d=current.deal,id=d.id;
    // Read editable values before locking the form while it saves.
    const values=Object.fromEntries(form),savedForm=e.target.id;
    const pending=[...dirtyForms].filter(id=>id!==savedForm).map(id=>({id,values:[...q(id).elements].filter(el=>el.name).map(el=>({name:el.name,value:el.value,checked:el.checked}))}));
    let saved=false;
    try{
      setBusy(true);q('deal-workspace-error').textContent='';
      if(e.target.id==='deal-agreement-form'){
        delete values.confirmed;
        current=await api('/api/deal-workspace/'+id+'/agreement',{method:'POST',body:JSON.stringify({terms:values,confirmed:form.has('confirmed'),version:current.agreement.version,deal_version:d.version,plan_version:current.version,message_id:current.latest_message?.id||null})});
        section='overview';toast('Agreement confirmed. Your campaign plan is updated.');
      }else if(e.target.id==='deal-followup-form'){
        current=await api('/api/deal-workspace/'+id+'/follow-up',{method:'PUT',body:JSON.stringify({version:d.version,follow_up:values.follow_up})});toast('Follow up saved.');
      }else{
        await api('/api/brands/'+id,{method:'PATCH',body:JSON.stringify({...d,...values,version:d.version})});
        current=await api('/api/deal-workspace/'+id);toast('Deal details saved.');
      }
      saved=true;dirtyForms.delete(savedForm);dirty=!!dirtyForms.size;
      queue=await api('/api/deal-workspace/attention');
    }catch(e){error(e.message);}finally{
      if(saved){
        render();
        for(const entry of pending){
          const form=q(entry.id);if(!form)continue;
          for(const value of entry.values){const input=form.elements.namedItem(value.name);if(input){input.value=value.value;if(input.type==='checkbox')input.checked=value.checked;}}
          const details=form.closest('details');if(details)details.open=true;
        }
      }
      setBusy(false);
    }
  });
  document.querySelector('main').insertAdjacentHTML('beforeend','<section id="view-deal-workspace" class="view brand-view" hidden></section>');
  window.addEventListener('replylane:view',e=>{
    if(e.detail!=='deal-workspace'){++epoch;return;}
    if(!selected){navigate('brands');return;}
    q('breadcrumb-current').textContent='Deal workspace';load();
  });
})();
