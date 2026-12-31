/* Creator invoicing uses the workspace session and never sends messages. */
(() => {
  const q = id => document.getElementById(id);
  const json = (method, payload) => ({method, body:JSON.stringify(payload)});
  const money = value => new Intl.NumberFormat('en-IN', {style:'currency',currency:'INR',minimumFractionDigits:2}).format((value || 0) / 100);
  const uid = () => crypto.randomUUID ? crypto.randomUUID() : '10000000-1000-4000-8000-100000000000'.replace(/[018]/g,c=>(c ^ crypto.getRandomValues(new Uint8Array(1))[0] & 15 >> c / 4).toString(16));
  const labels = {payment_unknown:'Payment unconfirmed',draft:'Draft',issued:'Ready to share',sent:'Sent',part_paid:'Partly paid',paid:'Paid',void:'Void',archived:'Archived'};
  let profile = null, records = [], drafts = [], active = 0, dirty = false, profileDirty = false, busy = false;
  let loadedView = '', loadEpoch = 0, filter = 'active', search = '', pendingSignature = null, signatureUrl = '';
  let billingFromEditor = false;
  let actionRecord = null, pendingAction = '', pendingPaymentId = '', reversePaymentId = '';
  let todayValue = '', lastTotals = null;
  const blank = () => ({campaign:'',client_name:'',client_address:'',client_gstin:'',client_pan:'',client_cin:'',client_email:'',description_note:'',terms:'',source:'',
    publication_date:'',invoice_date:'',due_date:'',date_reason:'',tax_mode:'none',tax_rate:'0',tax_inclusive:false,
    show_campaign:false,show_terms:false,include_signature:true,items:[{description:'',quantity:1,unit_price:''}]});
  const emptyRow = data => ({id:uid(),state:'draft',version:0,data:data || blank()});
  const current = () => drafts[active];
  const status = row => `<span class="inv-state ${esc(row.overdue?'overdue':row.status || row.state)}">${esc(row.overdue?'Overdue':labels[row.status || row.state])}</span>`;
  const button = (action, text, klass='secondary', extra='') => `<button type="button" class="button ${klass}" data-inv="${action}" ${extra}>${text}</button>`;
  const header = (eyebrow,title,copy,actions='') => `<div class="inv-heading"><div><p class="eyebrow">${eyebrow}</p><h1>${title}</h1><p>${copy}</p></div><div class="inv-heading-actions">${actions}</div></div>`;
  const field = (key,label,value='',type='text',extra='') => `<label for="inv-${key}">${label}</label><input id="inv-${key}" data-inv-field="${key}" type="${type}" value="${esc(value)}" ${extra}>`;
  const area = (key,label,value='',rows=2,extra='') => `<label for="inv-${key}">${label}</label><textarea id="inv-${key}" data-inv-field="${key}" rows="${rows}" ${extra}>${esc(value)}</textarea>`;
  const check = (key,label,checked=false) => `<label class="inv-check"><input id="inv-${key}" data-inv-field="${key}" type="checkbox" ${checked?'checked':''}><span>${label}</span></label>`;

  window.invoiceCanLeave = next => {
    if (busy && next !== view) { toast('Wait for the current invoice action to finish.'); return false; }
    if (next === view || (view === 'invoice-editor' && next === 'invoice-profile')) return true;
    const leavingInvoice = dirty && !(billingFromEditor && next === 'invoice-editor');
    if (leavingInvoice || profileDirty) {
      const changes = profileDirty ? (leavingInvoice ? 'billing details and invoice changes' : 'billing details') : 'invoice changes';
      if (!window.confirm('Leave without saving your ' + changes + '?')) return false;
    }
    if (leavingInvoice) dirty = false;
    profileDirty = false;
    return true;
  };
  window.addEventListener('beforeunload',event=>{if(dirty || profileDirty){event.preventDefault();event.returnValue='';}});
  async function getProfile(){profile = await api('/api/invoices/profile');todayValue=profile.today;return profile;}
  function fail(error){const node=q(view==='invoice-profile'?'inv-profile-error':'inv-error');if(node){node.textContent=error.message;node.scrollIntoView({block:'nearest'});}else toast(error.message,true);}
  function setBusy(value){busy=value;document.querySelectorAll('.invoice-view button[data-inv],.invoice-view input,.invoice-view select,.invoice-view textarea,#inv-action-form input,#inv-action-form textarea,#inv-action-submit,#inv-action-cancel').forEach(b=>b.disabled=value);}
  function notice(){return state?.mode==='sandbox'?'<div class="inv-note warning">Sandbox invoices are separate from the live workspace. Every downloaded PDF is marked as a sample and is not for payment.</div>':'';}
  function profileNotice(){
    const row=current();
    if(!row.reviewOpen || (row.editingIssued && !row.refreshCreator) || !profile?.missing?.length)return '';
    return '<div class="inv-note warning">Complete your billing details before confirming this invoice. Your draft will stay open while you edit them.</div>';
  }
  const billingButton=(hidden=false)=>button('profile','Billing details','secondary',hidden?'hidden':'');

  async function loadLedger(){
    const result=await api('/api/invoices');records=result.invoices;todayValue=result.today;
    const activeRows=records.filter(x=>['issued','sent'].includes(x.state)&&x.payment_confirmed!==false),unconfirmed=records.filter(x=>x.status==='payment_unknown').length;
    const outstanding=activeRows.reduce((s,r)=>s+r.balance,0),overdue=activeRows.filter(r=>r.overdue).reduce((s,r)=>s+r.balance,0),paid=activeRows.reduce((s,r)=>s+r.cash_received,0);
    q('view-invoices').innerHTML=header('Your business','Invoices','Create, share, and track the work you get paid for.',billingButton()+button('new','New invoice +','primary'))+notice()+
      `<div class="inv-stats"><div class="inv-stat"><span>Outstanding</span><strong>${money(outstanding)}</strong><span>Confirmed balances only</span></div><div class="inv-stat"><span>Overdue</span><strong>${money(overdue)}</strong><span>From confirmed due dates</span></div><div class="inv-stat"><span>Cash received</span><strong>${money(paid)}</strong><span>Withholding tracked separately</span></div></div>
      ${unconfirmed?`<div class="inv-note">${unconfirmed} imported invoice${unconfirmed===1?'':'s'} need payment confirmation. Their amounts are excluded from outstanding and overdue totals.</div>`:''}<div class="inv-toolbar"><input id="inv-search" type="search" aria-label="Search invoices" placeholder="Find a campaign, client, or invoice number" value="${esc(search)}"><select id="inv-filter" aria-label="Filter invoices">${[['active','All active'],['draft','Drafts'],['unpaid','Outstanding'],['payment_unknown','Payment unconfirmed'],['overdue','Overdue'],['paid','Paid'],['void','Void'],['archived','Archived']].map(([v,l])=>`<option value="${v}" ${filter===v?'selected':''}>${l}</option>`).join('')}</select>${button('refresh',icon('refresh'),'secondary inv-refresh','aria-label="Refresh invoices" title="Refresh invoices"')}</div><div id="inv-list"></div><p class="inv-muted">Downloading a PDF does not mark it as sent or paid. Payment status changes only when you record it.</p>`;
    renderList();
  }
  function renderList(){
    const list=records.filter(r=>filter==='active'?r.state!=='archived':filter==='unpaid'?['issued','sent'].includes(r.state)&&r.payment_confirmed!==false&&r.balance>0:filter==='payment_unknown'?r.status==='payment_unknown':filter==='overdue'?r.overdue:filter==='paid'?r.status==='paid':r.state===filter).filter(r=>[r.campaign,r.client_name,r.number].join(' ').toLowerCase().includes(search.toLowerCase()));
    q('inv-list').innerHTML=list.length?list.map(r=>`<article class="inv-row"><div><h3>${esc(r.campaign || r.client_name || 'Untitled draft')}</h3><small>${esc(r.client_name || 'Client name needed')}</small><small>${esc(r.number || 'Not numbered')} · ${esc(r.invoice_date || 'Date needed')}</small></div><div><div class="inv-row-total">${money(r.totals.total)}</div><small>${r.payment_confirmed===false?'Balance unconfirmed':['issued','sent'].includes(r.state)?money(r.balance)+' remaining':'INR'}</small></div><div>${status(r)}<button type="button" class="text-button" data-inv="open" data-id="${esc(r.id)}">${r.state==='draft'?'Edit draft':'View invoice'} ↗</button></div></article>`).join(''):
      `<div class="inv-empty"><h2>${records.length?'No matching invoices.':'Ready for your first invoice?'}</h2><p>${records.length?'Try another filter or search.':'Save your billing details once and they’ll appear on each new invoice. You can also start a draft and finish setup later.'}</p></div>`;
  }
  async function newInvoice(){await getProfile();drafts=[emptyRow()];active=0;dirty=false;profileDirty=false;navigate('invoice-editor');}
  async function openInvoice(id){const result=await Promise.all([api('/api/invoices/'+id),getProfile()]);drafts=[result[0]];active=0;dirty=false;profileDirty=false;navigate('invoice-editor');}
  const extractedLabels={client_name:'Billing name',client_address:'Billing address',client_gstin:'Client GSTIN',campaign:'Campaign',items:'Invoice items',invoice_date:'Invoice date',publication_date:'Publication date',due_date:'Due date',terms:'Payment terms'};
  function showExtracted(key,value){return key==='items'?value.map(i=>`${i.description||'Description needed'} · ${i.quantity} × ${i.unit_price?'INR '+i.unit_price:'Price needed'}`).join('\n'):value;}
  function hasValue(key,data){return key==='items'?data.items.some(i=>i.description||Number(i.unit_price)>0):Boolean(data[key]);}
  window.invoiceOpen=openInvoice;
  function importPanel(row){const result=row.extraction;
    return `<section class="inv-panel inv-import"><p class="eyebrow">START WITH WHAT YOU HAVE</p><h2>Start from a brief or invoice</h2><p>Paste the message as written or upload a screenshot or PDF. Prices can be written in normal sentences. Review the suggestions, then fill in anything missing.</p><label for="inv-import-message">Billing message</label><textarea id="inv-import-message" rows="4" maxlength="12000" placeholder="For example: We agreed on 12k for one non collab reel with ad rights. Please invoice our company…">${esc(row.data.source)}</textarea><div class="inv-import-actions"><div><label for="inv-import-file">Screenshot or PDF, optional</label><input id="inv-import-file" type="file" accept="image/png,image/jpeg,image/webp,application/pdf,.pdf"><small>PDF, PNG, JPG or WebP, up to 6 MB. PDFs can have up to 10 pages. You can also paste an image here.</small>${row.importFile?`<p class="inv-file-name">${esc(row.importFile.name||'Pasted screenshot')} ${button('clear-import-file','Remove file','secondary')}</p>`:''}</div>${button('extract','Find billing details','primary')}</div><p class="inv-muted">Processed locally. Your saved creator and bank details stay in your creator profile. Nothing is issued or sent by this step.</p><p id="inv-import-error" class="inv-error" role="alert"></p><div id="inv-extraction-result" aria-live="polite">${result?extractionHtml(result,row.data):''}</div></section>`;
  }
  function extractionHtml(result,data){const entries=Object.entries(result.fields);
    return `<div class="inv-extraction"><h3>Review what we found</h3><p>Choose the details to use. Existing values and details that need confirmation are left unchecked.</p>${result.warnings.map(w=>`<p class="inv-note warning">${esc(w)}</p>`).join('')}<div class="inv-suggestions">${entries.map(([key,value])=>`<label class="inv-suggestion"><input type="checkbox" data-inv-suggestion="${esc(key)}" ${hasValue(key,data)||(result.review_fields||[]).includes(key)?'':'checked'}><span><strong>${esc(extractedLabels[key])}</strong><span class="inv-suggested-value">${esc(showExtracted(key,value))}</span>${result.field_notes?.[key]?`<small class="inv-suggestion-note">${esc(result.field_notes[key])}</small>`:''}${result.evidence?.[key]?`<small class="inv-evidence">Source: ${esc(result.evidence[key])}</small>`:''}${hasValue(key,data)?`<small>Current: ${esc(showExtracted(key,data[key]))}</small>`:''}</span></label>`).join('')}</div><details><summary>Text used for these suggestions</summary><pre>${esc(result.source_text)}</pre></details><div class="inv-actions">${button('apply-extraction',entries.length?'Use selected details':'Keep text for reference','primary')}</div></div>`;
  }
  function missingDetails(){const d=current().data,missing=[];if(!d.client_name)missing.push('billing name');if(!d.client_address)missing.push('billing address');if(!d.invoice_date)missing.push('invoice date');if(d.items.some(i=>!i.description))missing.push('item description');if(d.items.some(i=>!i.unit_price||Number(i.unit_price)<=0))missing.push('item price');return missing.length?'Still to complete: '+missing.join(', ')+'. You can edit every detail before generating.':'Billing fields are filled. Review the details and tax treatment before '+(current().editingIssued?'saving.':'generating.');}
  async function extractInvoice(){const row=current(),payload=new FormData();payload.append('message',row.data.source);if(row.importFile)payload.append('attachment',row.importFile);q('inv-import-error').textContent='Reading billing details…';try{const response=await fetch('/api/invoices/extract',{method:'POST',credentials:'same-origin',headers:{'X-CSRF-Token':csrfToken},body:payload});const result=await response.json().catch(()=>({error:'The billing details could not be read.'}));if(!response.ok)throw Error(result.error||'The billing details could not be read.');row.extraction=result;renderEditor();q('inv-extraction-result').scrollIntoView({block:'nearest'});}catch(error){q('inv-import-error').textContent=error.message;} }
  function applyExtraction(){const row=current(),result=row.extraction;if(!result)return;document.querySelectorAll('[data-inv-suggestion]:checked').forEach(el=>{const key=el.dataset.invSuggestion;if(Object.hasOwn(result.fields,key))row.data[key]=structuredClone(result.fields[key]);});row.entryMode='manual';row.data.source=result.source_text;row.extraction=null;row.importFile=null;dirty=true;renderEditor();q('inv-editor-form').scrollIntoView({block:'start'});toast('Selected details filled. Complete and review the invoice below.');}
  function stageInvoiceFile(file){if(!file||!current()||current().state!=='draft')return;if(!(['image/png','image/jpeg','image/webp','application/pdf'].includes(file.type)||(['','application/octet-stream'].includes(file.type)&&/\.pdf$/i.test(file.name)))||file.size>6*1024*1024){q('inv-import-error').textContent='Choose a PDF, PNG, JPG or WebP file up to 6 MB. PDFs can have up to 10 pages.';return;}current().entryMode='import';current().reviewOpen=false;current().importFile=file;current().extraction=null;dirty=true;renderEditor();}
  function optionalSection(key, title, contents, open = false) {
    const expanded = current().panels?.[key] ?? open;
    return `<details class="inv-optional" data-inv-panel="${key}" ${expanded ? 'open' : ''}><summary>${title}</summary><div>${contents}</div></details>`;
  }
  function renderEditor(){
    if(!drafts.length){navigate('invoices');return;}
    const row=current(),d=row.data;
    const target=q('view-invoice-editor');
    target.classList.toggle('is-reviewing', !!row.reviewOpen);
    if(row.state!=='draft'&&!row.editingIssued){target.classList.remove('is-reviewing');renderDetail();return;}
    if (!row.entryMode && !row.version && !dirty && !d.client_name && !d.source) {
      target.innerHTML=header('NEW INVOICE','How would you like to start?','Choose a starting point. You will review everything before generating your invoice.',button('ledger','Back to invoices'))+
        `<div class="inv-entry-choices"><section class="brand-panel"><h2>Enter details</h2><p>Add the client, work and amount yourself.</p>${button('entry-manual','Enter manually','primary')}</section><section class="brand-panel"><h2>Use a brief or invoice</h2><p>Paste a message or upload a screenshot or PDF, then review the suggested details.</p>${button('entry-import','Import details')}</section></div><p id="inv-error" class="inv-error" role="alert"></p>`;
      return;
    }
    row.entryMode ||= 'manual';
    const reviewing = !!row.reviewOpen;
    const importing = row.entryMode === 'import' && !reviewing;
    target.innerHTML=header('', reviewing ? 'Review your invoice' : row.editingIssued ? 'Edit '+esc(row.number) : 'Invoice draft',
      reviewing ? 'Check the preview and confirm the details before '+(row.editingIssued ? 'saving your changes.' : 'generating the final PDF.') : 'Add the client, work and amount. Optional details are below.',
      (reviewing ? button('edit-details','Edit invoice') : button(row.editingIssued?'cancel-edit':'ledger',row.editingIssued?'Back to invoice':'Back to invoices'))+
      billingButton(row.editingIssued && !row.refreshCreator))+
      (d.deal_origin?`<div class="inv-note">Created from the deal’s confirmed agreement, revision ${esc(d.deal_origin.agreement_version)}. This draft starts with the full fee and saved tax settings. Verify the legal billing name and address before generating. Editing the invoice does not change the agreement. <button type="button" class="button secondary" data-deal-tab="overview" data-id="${esc(d.deal_origin.deal_id)}">View source deal</button></div>`:'')+
      `<div id="inv-billing-notice">${profileNotice()}</div>`+
      (row.editingIssued ? '<p class="inv-muted">Your invoice number and payment history stay the same. Previous PDFs remain in Invoice history.</p>' : '')+
      (!reviewing && drafts.length>1 ? `<div class="inv-tabs" aria-label="Separate invoices">${drafts.map((r,i)=>`<button type="button" data-inv="tab" data-index="${i}" aria-pressed="${active===i}">${i+1}. ${esc(r.data.campaign || 'Invoice draft')}</button>`).join('')}</div>` : '')+
      (!reviewing && !row.editingIssued ? `<div class="inv-editor-toolbar">${button('entry-manual','Enter manually',row.entryMode==='manual'?'secondary selected':'secondary')}${button('entry-import','Import details',importing?'secondary selected':'secondary')}</div>` : '')+
      (importing ? importPanel(row) : '')+
      `<div class="inv-editor-grid" ${importing?'hidden':''}><form id="inv-editor-form" class="inv-panel inv-editor-form-panel" autocomplete="off">
      <h2>Client details</h2>${field('client_name','Bill to: legal entity',d.client_name,'text','maxlength="200"')}${area('client_address','Billing address',d.client_address,3,'maxlength="1000"')}
      ${optionalSection('client','Additional client details',field('campaign','Campaign name',d.campaign,'text','maxlength="180"')+field('client_gstin','Client GSTIN, if supplied',d.client_gstin,'text','maxlength="15"')+field('client_pan','Client PAN, optional',d.client_pan||'','text','maxlength="10"')+field('client_cin','Client CIN, optional',d.client_cin||'','text','maxlength="21"')+field('client_email','Billing email, optional',d.client_email||'','email','maxlength="200"'))}
      <hr class="inv-divider"><h2>Work and amount</h2><div id="inv-items" class="inv-items">${itemsHtml(d)}</div>${button('add-item','Add line item')}
      <div class="inv-fields"><div>${field('invoice_date','Invoice date',d.invoice_date,'date')}</div><div>${field('due_date','Confirmed due date, optional',d.due_date,'date')}</div></div>
      <label for="inv-tax_mode">Tax treatment</label><select id="inv-tax_mode" data-inv-field="tax_mode">${[['none','No GST applied'],['igst','IGST'],['cgst_sgst','CGST + SGST']].map(([v,l])=>`<option value="${v}" ${v===d.tax_mode?'selected':''}>${l}</option>`).join('')}</select>
      <div id="inv-tax-details" ${d.tax_mode==='none'?'hidden':''}>${field('tax_rate','Total GST rate, percent',d.tax_rate,'number','min="0" max="50" step="0.01"')}${check('tax_inclusive','Agreed prices already include tax',d.tax_inclusive)}<p class="inv-muted">Confirm the rate and treatment agreed for this invoice.</p></div>
      ${optionalSection('terms','Publication date and payment terms',field('publication_date','Publication date',d.publication_date,'date')+'<p class="inv-muted">The publication date suggests the invoice date. A different date needs a reason.</p>'+`<div id="inv-reason" ${!d.publication_date||d.publication_date===d.invoice_date?'hidden':''}>${field('date_reason','Reason for a different invoice date',d.date_reason,'text','maxlength="300"')}</div>`+area('terms','Payment terms, kept internally',d.terms,3,'maxlength="2000"'), !!d.publication_date && d.publication_date!==d.invoice_date)}
      ${optionalSection('pdf','PDF preferences',check('show_campaign','Show campaign title',d.show_campaign)+check('show_terms','Show payment terms and due date',d.show_terms)+check('include_signature','Include saved signature',d.include_signature)+area('description_note','Additional invoice note, optional',d.description_note,2,'maxlength="1000"'))}
      ${row.editingIssued?optionalSection('creator','Creator and payment details',`<label class="inv-check"><input id="inv-refresh-creator" type="checkbox" ${row.refreshCreator?'checked':''}><span>Use latest billing details, including Branch and UPI ID</span></label><p class="inv-muted">Leave unchecked to keep the details saved on this invoice.</p>`):''}
      <p id="inv-missing" class="inv-muted" aria-live="polite">${esc(missingDetails())}</p></form>
      <aside class="inv-preview"><button type="button" class="button secondary mobile-preview-button" data-inv="preview-toggle" aria-expanded="${!!row.previewOpen}" aria-controls="inv-preview-body">Invoice preview <span>⌄</span></button><div id="inv-preview-body" class="inv-preview-body ${row.previewOpen?'':'collapsed'}"><div class="inv-preview-title"><span>${reviewing?'Invoice preview':'Live invoice preview'}</span><span>${row.editingIssued?'Unsaved changes':'Draft'}</span></div><div id="inv-paper" class="inv-paper"></div><p id="inv-filename" class="inv-filename"></p><p class="inv-muted">${row.editingIssued?'Review the updated details before saving.':'Your final PDF uses your saved billing details.'}</p></div></aside></div>
      <section class="inv-panel inv-footer inv-review-panel" ${!reviewing?'hidden':''}>
        <label class="inv-check"><input id="inv-reviewed" type="checkbox"><span>I have checked the client and creator billing details, amount, date, and tax treatment.</span></label>
        <div class="inv-actions">${button('edit-details','Edit details')}${row.editingIssued?button('save-revision','Save changes','primary'):button('issue','Generate this invoice ↗','primary')}</div>
        <p class="inv-muted">${row.editingIssued?'Saving updates this invoice. Download and share the updated PDF when ready.':'Generating reserves an invoice number and saves its PDF. Nothing is sent automatically.'}</p>
      </section><p id="inv-error" class="inv-error" role="alert"></p>
      ${!reviewing?`<div class="inv-draft-bar"><p id="inv-draft-status">${dirty?'Unsaved changes':row.version?'Saved draft':'Not saved yet'}</p><div class="inv-actions">${row.editingIssued?button('cancel-edit','Cancel'):button('save','Save '+(drafts.length>1?'all drafts':'draft'))}${!importing?button('review-invoice',row.editingIssued?'Review changes':'Review invoice','primary'):button('entry-manual','Continue to details','primary')}</div></div>`:''}
      ${!reviewing&&!row.editingIssued?`<details class="inv-optional"><summary>More draft actions</summary><div class="inv-actions">${drafts.length<10?button('add-draft','Add separate invoice'):''}${button('draft-pdf','Download draft PDF')}${row.version?button('archive','Archive draft'):''}</div></details>`:''}`;
    renderPaper();
  }
  function itemsHtml(d){return d.items.map((item,i)=>`<div class="inv-item"><div class="inv-item-top"><span>Item ${i+1}</span>${d.items.length>1?`<button type="button" class="text-button" data-inv="remove-item" data-index="${i}">Remove</button>`:''}</div><label for="inv-item-desc-${i}">Description</label><textarea id="inv-item-desc-${i}" data-item="${i}" data-key="description" rows="2" maxlength="1000">${esc(item.description)}</textarea><div class="inv-fields"><div><label for="inv-item-qty-${i}">Quantity</label><input id="inv-item-qty-${i}" data-item="${i}" data-key="quantity" type="number" value="${item.quantity}" min="1" max="999" step="1"></div><div><label for="inv-item-price-${i}">Unit price, INR</label><input id="inv-item-price-${i}" data-item="${i}" data-key="unit_price" type="number" value="${esc(item.unit_price)}" min="0" max="100000000" step="0.01"></div></div></div>`).join('');}
  function localTotals(d){const subtotal=d.items.reduce((s,i)=>s+Math.round((Number(i.unit_price)||0)*100)*(Number(i.quantity)||0),0),rate=d.tax_mode==='none'?0:Math.round((Number(d.tax_rate)||0)*100),base=d.tax_inclusive?Math.round(subtotal*10000/(10000+rate)):subtotal,tax=d.tax_inclusive?subtotal-base:Math.round(base*rate/10000),cgst=d.tax_mode==='cgst_sgst'?Math.round(tax/2):0;return{items_total:subtotal,subtotal:base,tax,cgst,sgst:d.tax_mode==='cgst_sgst'?tax-cgst:0,igst:d.tax_mode==='igst'?tax:0,total:base+tax};}
  function previewCreator(row){return row.editingIssued&&row.refreshCreator?{...row.data.creator,...profile}:(row.data.creator||profile||{});}
  function amountInWords(cents){
    const small='Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen Seventeen Eighteen Nineteen'.split(' '), tens=['','','Twenty','Thirty','Forty','Fifty','Sixty','Seventy','Eighty','Ninety'];
    function words(n){if(n<20)return small[n];if(n<100)return tens[Math.floor(n/10)]+(n%10?' '+small[n%10]:'');for(const [scale,label] of [[10000000,'Crore'],[100000,'Lakh'],[1000,'Thousand'],[100,'Hundred']]){if(n>=scale)return words(Math.floor(n/scale))+' '+label+(n%scale?' '+words(n%scale):'');}}
    if(!Number.isSafeInteger(cents)||cents<0)return 'Enter a valid amount';
    const rupees=Math.floor(cents/100),paise=cents%100;
    return words(rupees)+(rupees===1?' Rupee':' Rupees')+(paise?' and '+words(paise)+(paise===1?' Paisa':' Paise'):'')+' Only';
  }
  function paperDate(value){if(!/^\d{4}-\d{2}-\d{2}$/.test(value||''))return 'Date needed';const date=new Date(value+'T12:00:00Z');return Number.isNaN(date.valueOf())?'Date needed':new Intl.DateTimeFormat('en-GB',{day:'numeric',month:'long',year:'numeric',timeZone:'UTC'}).format(date);}
  function paperHtml(row){const d=row.data,p=previewCreator(row),t=row.state==='draft'||row.editingIssued?localTotals(d):row.totals;lastTotals=t;
    const identifiers=[d.client_pan?'PAN: '+d.client_pan:'',d.client_cin?'CIN: '+d.client_cin:''].filter(Boolean).join('  |  ');
    const payment=[['Account holder',p.account_name||'Not provided'],['Bank',p.bank_name||'Not provided'],['Account number',p.account_number||'Not provided'],['IFSC',p.ifsc||'Not provided'],...(p.bank_branch?[['Branch',p.bank_branch]]:[]),...(p.upi_id?[['UPI ID',p.upi_id]]:[])];
    return `<div class="inv-paper-heading"><h2>${row.state==='void'?'VOID':row.state==='draft'?'DRAFT':'INVOICE'}</h2><div><strong>${esc(row.number || 'Not numbered')}</strong><br>Date: ${esc(paperDate(d.invoice_date))}</div></div>
      ${row.editingIssued?'<p class="inv-muted">Preview of updated invoice</p>':''}${state?.mode==='sandbox'?'<div class="inv-sample">SANDBOX SAMPLE · NOT FOR PAYMENT</div>':''}${row.state==='void'?`<div class="inv-sample">Voided: ${esc(d.void_reason)}</div>`:''}${d.import_info?'<p class="inv-muted">Imported copy. Recreated from an existing invoice with its recorded number and date.</p>':''}
      <div class="inv-paper-block inv-paper-sender"><span class="inv-paper-label">BILLED BY</span><strong class="inv-paper-name">${esc(p.legal_name || 'Creator name needed')}</strong><div>${esc(p.address || 'Creator address needed')}</div>${[['PAN',p.pan],['GSTIN',p.gstin],['Phone',p.phone],['Email',p.email]].filter(([,v])=>v).map(([label,value])=>`<div>${label}: ${esc(value)}</div>`).join('')}</div>
      <div class="inv-paper-block inv-paper-recipient"><span class="inv-paper-label">BILLED TO</span><strong class="inv-paper-name">${esc(d.client_name || 'Billing name needed')}</strong><div>${esc(d.client_address || 'Billing address needed')}</div>${d.client_gstin?'<div class="inv-paper-gstin">GSTIN: '+esc(d.client_gstin)+'</div>':''}${identifiers?'<div class="inv-paper-identifiers">'+esc(identifiers)+'</div>':''}${d.client_email?'<div class="inv-paper-identifiers">'+esc(d.client_email)+'</div>':''}</div>
      ${d.show_campaign&&d.campaign?'<div class="inv-paper-block"><strong>'+esc(d.campaign)+'</strong></div>':''}
      <table aria-label="Invoice line items"><colgroup><col class="inv-desc-col"><col class="inv-qty-col"><col class="inv-rate-col"><col class="inv-amount-col"></colgroup><thead><tr><th>DESCRIPTION</th><th>QTY</th><th>RATE</th><th>AMOUNT</th></tr></thead><tbody>${d.items.map(i=>{const lines=(i.description||'Description needed').split('\n');return `<tr><td><strong>${esc(lines.shift())}</strong>${lines.length?'<div>'+esc(lines.join('\n'))+'</div>':''}</td><td>${esc(i.quantity)}</td><td>${money(Math.round((Number(i.unit_price)||0)*100))}</td><td>${money(Math.round((Number(i.unit_price)||0)*100)*(Number(i.quantity)||0))}</td></tr>`;}).join('')}</tbody></table>
      ${d.tax_mode!=='none'?`<div class="inv-paper-total"><span>Subtotal</span><span>${money(t.subtotal)}</span></div>`:''}${d.tax_mode==='igst'?`<div class="inv-paper-total"><span>IGST (${esc(d.tax_rate)}%)</span><span>${money(t.igst)}</span></div>`:''}${d.tax_mode==='cgst_sgst'?`<div class="inv-paper-total"><span>CGST (${Number(d.tax_rate)/2}%)</span><span>${money(t.cgst)}</span></div><div class="inv-paper-total"><span>SGST (${Number(d.tax_rate)/2}%)</span><span>${money(t.sgst)}</span></div>`:''}<div class="inv-paper-total grand"><span>TOTAL AMOUNT</span><span>${money(t.total)}</span></div>
      <div class="inv-paper-words">Amount in words: ${esc(amountInWords(t.total))}</div>
      ${d.description_note?'<div class="inv-paper-block">'+esc(d.description_note)+'</div>':''}${d.show_terms&&(d.terms||d.due_date)?'<div class="inv-paper-block"><span class="inv-paper-label">PAYMENT TERMS</span>'+esc(d.terms)+(d.due_date?'<div>Due date: '+esc(paperDate(d.due_date))+'</div>':'')+'</div>':''}
      <div class="inv-paper-payment"><strong>BANK DETAILS FOR PAYMENT</strong><div class="inv-paper-bank">${payment.map(([label,value])=>`<span>${label}</span><strong>${esc(value)}</strong>`).join('')}</div>
      ${d.include_signature?(p.has_signature?`<div class="inv-paper-signature"><strong>For ${esc(p.legal_name)}</strong><img alt="Saved creator signature" src="${row.state==='draft'||(row.editingIssued&&row.refreshCreator)?'/api/invoices/profile/signature?v='+profile.version:'/api/invoices/'+encodeURIComponent(row.id)+'/signature?v='+row.version}"><span>Authorized Signatory</span></div>`:'<p class="inv-muted">Add a signature in Billing details, or turn it off in PDF preferences.</p>'):''}</div><div class="inv-paper-rule"></div>`;
  }
  function renderPaper(){q('inv-paper').innerHTML=paperHtml(current());const d=current().data,p=previewCreator(current());q('inv-filename').textContent=(p.display_name||p.legal_name||'Creator')+'_'+(d.campaign||'Invoice')+'_'+(current().number||'Draft')+'.pdf';}
  function editInput(el){
    if(!current()||(current().state!=='draft'&&!current().editingIssued))return;const d=current().data;
    if(el.id==='inv-refresh-creator'){
      current().refreshCreator=el.checked;
      q('view-invoice-editor').querySelector('[data-inv="profile"]').hidden=!el.checked;
    }
    else if(el.dataset.item!==undefined){const i=Number(el.dataset.item),key=el.dataset.key;d.items[i][key]=key==='quantity'?Number(el.value):el.value;}
    else if(el.dataset.invField){const key=el.dataset.invField,previous=d.publication_date;d[key]=el.type==='checkbox'?el.checked:el.value;if(key==='publication_date'&&(!d.invoice_date||d.invoice_date===previous)){d.invoice_date=d.publication_date;q('inv-invoice_date').value=d.invoice_date;}if(key==='tax_mode'&&d.tax_mode==='none'){d.tax_rate='0';q('inv-tax_rate').value='0';}}
    else return;
    dirty=true;q('inv-reviewed').checked=false;q('inv-reason').hidden=!d.publication_date||d.publication_date===d.invoice_date;q('inv-missing').textContent=missingDetails();q('inv-tax-details').hidden=d.tax_mode==='none';if(q('inv-draft-status'))q('inv-draft-status').textContent='Unsaved changes';renderPaper();
  }
  async function saveDrafts(){
    const fresh=drafts.filter(r=>!r.version);
    if(fresh.length){const result=await api('/api/invoices/batch',json('POST',{drafts:fresh.map(r=>({id:r.id,data:r.data}))}));for(const row of result.invoices){const i=drafts.findIndex(x=>x.id===row.id);drafts[i]={...drafts[i],...row};}}
    for(let i=0;i<drafts.length;i++){const r=drafts[i];if(r.state==='draft'&&!fresh.some(x=>x.id===r.id))drafts[i]={...r,...await api('/api/invoices/'+r.id,json('PUT',{version:r.version,data:r.data}))};}
    dirty=false;return current();
  }
  function renderDetail(){const row=current(),d=row.data,canPay=['issued','sent'].includes(row.state);
    q('view-invoice-editor').innerHTML=header('EVERY INVOICE HAS A HISTORY',esc(row.number||'Archived draft'),esc(d.campaign||d.client_name||'Invoice'),button('ledger','Back to invoices'))+notice()+
      (d.deal_origin?`<div class="inv-note">Created from confirmed agreement revision ${esc(d.deal_origin.agreement_version)}. <button type="button" class="button secondary" data-deal-tab="overview" data-id="${esc(d.deal_origin.deal_id)}">View source deal</button></div>`:'')+
      (row.imported?'<div class="inv-note">Imported from existing invoice history. The downloadable PDF is a recreated copy with the recorded invoice number and date.</div>':'')+
      `<div class="inv-tabs">${drafts.length>1?drafts.map((r,i)=>`<button type="button" data-inv="tab" data-index="${i}" aria-pressed="${i===active}">${i+1}. ${esc(r.data.campaign||'Invoice')}</button>`).join(''):''}</div>
      <div class="inv-detail-meta">${status(row)} · ${row.state==='archived'?'This draft has no invoice number.':row.state==='void'?'Voided invoice.':'Edit invoice to update its details.'}</div>
      <div class="inv-actions inv-detail-actions"><a class="button primary" href="/api/invoices/${encodeURIComponent(row.id)}/pdf">Download ${row.state==='void'?'void ':''}PDF ↗</a>${canPay?button('edit-issued','Edit invoice'):''}${row.state==='issued'?button('sent','Mark as sent'):''}${canPay&&row.balance>0?button('payment','Record payment'):''}${button('duplicate','Duplicate as new draft')}${canPay?button('void','Void invoice'):''}${row.state==='archived'?button('restore','Restore draft'):''}</div>
      <div class="inv-locked-grid"><div class="inv-paper">${paperHtml(row)}</div><div><div class="inv-panel"><h2>Payment tracking</h2><div class="inv-paper-total"><span>Invoice total</span><span>${money(row.totals.total)}</span></div><div class="inv-paper-total"><span>Cash received</span><span>${row.payment_confirmed===false?'Unconfirmed':money(row.cash_received)}</span></div><div class="inv-paper-total"><span>Withholding recorded</span><span>${row.payment_confirmed===false?'Unconfirmed':money(row.withheld)}</span></div><div class="inv-paper-total grand"><span>Remaining</span><span>${row.payment_confirmed===false?'Unconfirmed':money(row.balance)}</span></div>${canPay&&row.payment_confirmed===false?'<p class="inv-muted">The source does not confirm payment. Record payments received, or confirm the invoice is fully unpaid.</p>'+button('confirm_unpaid','Confirm fully unpaid'):''}<p class="inv-muted">${d.due_date?'Confirmed due date: '+esc(d.due_date):'No due date confirmed.'}</p>
      ${(d.payments||[]).map(p=>`<div class="inv-payment ${p.reversed?'reversed':''}"><div>${money(p.amount)} cash${p.withheld?' + '+money(p.withheld)+' withholding':''}<div class="inv-muted">${esc(p.date)} · ${esc(p.reference||'No reference')}${p.reversed?'<br>Reversed: '+esc(p.reversal_reason):''}</div></div>${!p.reversed?`<button class="text-button" type="button" data-inv="reverse-payment" data-payment="${esc(p.id)}">Reverse</button>`:''}</div>`).join('')||'<p class="inv-muted">No payments recorded.</p>'}</div>
      <div class="inv-panel"><h3>Internal payment terms</h3><p class="inv-internal-text">${esc(d.terms||'No payment terms saved.')}</p><p class="inv-muted">${d.show_terms?'These terms are included in the PDF.':'These terms are hidden from the PDF.'}</p>${d.source?'<details><summary>'+ (d.deal_origin?'Source agreement':'Original brand message') +'</summary><p class="inv-internal-text">'+esc(d.source)+'</p></details>':''}<details class="inv-history"><summary>Invoice history</summary><ol>${(d.history||[]).map(e=>`<li>${esc(e.action)} · ${new Date(e.at*1000).toLocaleString()}${e.reason?'<br>'+esc(e.reason):''}${e.previous_revision?`<br><a href="/api/invoices/${encodeURIComponent(row.id)}/revisions/${e.previous_revision}/pdf">Download previous version ${e.previous_revision}</a>`:''}</li>`).join('')}</ol></details></div></div></div><p id="inv-error" class="inv-error" role="alert"></p>`;
  }

  function profileField(key,label,value,extra=''){return `<div><label for="inv-profile-${key}">${label}</label><input id="inv-profile-${key}" data-profile="${key}" value="${esc(value||'')}" ${extra}></div>`;}
  function billingBackButton(){
    return billingFromEditor ? button('resume-invoice',current().reviewOpen?'Back to review':'Back to draft') : button('ledger','Back to invoices');
  }
  function renderProfile(){
    pendingSignature=null;releaseSignatureUrl();
    q('view-invoice-profile').innerHTML=header('Invoices','Billing details','Manage your invoice identity, bank details, signature and numbering.',billingBackButton())+notice()+
      `<form id="inv-profile-form" autocomplete="off"><div class="inv-grid"><div class="inv-panel"><h2>Creator identity</h2>${profileField('legal_name','Legal name',profile.legal_name,'maxlength="200"')}${profileField('display_name','Creator name in filenames',profile.display_name,'maxlength="200"')}<label for="inv-profile-address">Billing address</label><textarea id="inv-profile-address" data-profile="address" rows="3" maxlength="1000">${esc(profile.address)}</textarea>${profileField('email','Email, optional',profile.email,'type="email" maxlength="200"')}${profileField('phone','Phone, optional',profile.phone,'type="tel" maxlength="40"')}${profileField('pan','PAN',profile.pan,'maxlength="10"')}<label for="inv-profile-gst_status">Creator GST registration</label><select id="inv-profile-gst_status" data-profile="gst_status">${[['unknown','Choose status'],['not_registered','Not registered'],['registered','Registered']].map(([v,l])=>`<option value="${v}" ${profile.gst_status===v?'selected':''}>${l}</option>`).join('')}</select>${profileField('gstin','Creator GSTIN, if registered',profile.gstin,'maxlength="15"')}</div>
      <div class="inv-panel"><h2>Bank details</h2>${profileField('account_name','Account holder',profile.account_name,'maxlength="200"')}${profileField('bank_name','Bank name',profile.bank_name,'maxlength="200"')}${profileField('account_number','Account number',profile.account_number,'inputmode="numeric" maxlength="34"')}${profileField('ifsc','IFSC',profile.ifsc,'maxlength="11"')}${profileField('bank_branch','Branch, optional',profile.bank_branch,'maxlength="200"')}${profileField('upi_id','UPI ID, optional',profile.upi_id,'maxlength="200" placeholder="name@bank" autocapitalize="none" spellcheck="false"')}<p class="inv-muted">Saved branch and UPI ID appear in the payment details on your invoice previews and PDFs.</p><hr class="inv-divider"><h2>Your signature</h2><div id="inv-signature-preview" class="inv-profile-signature">${profile.has_signature?`<img src="/api/invoices/profile/signature?v=${profile.version}" alt="Saved creator signature">`:'No signature saved yet'}</div><label for="inv-signature-file">Choose a PNG or JPG image</label><input type="file" id="inv-signature-file" accept="image/png,image/jpeg"><p class="inv-signature-help">Up to 900 KB. You can also paste an image while this page is open. Review the image, then save it. The exact signature image is reused without AI.</p><div class="inv-signature-actions">${button('save-signature','Save signature','secondary','id="inv-save-signature" disabled')}${profile.has_signature?'<button class="text-button danger-text" type="button" data-inv="remove-signature">Remove saved signature</button>':''}</div><p class="inv-muted">Changes apply to future invoices. Issued invoices keep their saved signature.</p></div>
      <div class="inv-panel"><h2>Invoice numbering</h2>${profileField('prefix','Series prefix',profile.prefix,'maxlength="10" placeholder="SM"')}<p class="inv-muted">Numbers use prefix / financial year / sequence, for example SM/2026-27/07. Drafts do not consume numbers.</p><label class="inv-check"><input id="inv-configure-series" type="checkbox"><span>Set or advance a numbering series</span></label><div id="inv-series-fields" hidden><div class="inv-fields"><div><label for="inv-series-year">Financial year</label><input id="inv-series-year" value="${esc(profile.fiscal_year)}" maxlength="7"></div><div><label for="inv-series-next">Next unused number</label><input id="inv-series-next" type="number" min="1" max="999999" step="1" value="1"></div></div><label class="inv-check"><input id="inv-series-confirm" type="checkbox"><span>I have checked invoices already created outside JustCreate. This is the next unused number.</span></label></div><div class="inv-series-list">${profile.series.length?profile.series.map(s=>`<div>${esc(s.prefix)}/${esc(s.fiscal_year)}/ · next ${s.next_number}</div>`).join(''):'No numbering series configured yet.'}</div><p class="inv-muted">For an existing sequence ending at 06, choose 7. Configure a new financial year before issuing an invoice in that year. Numbers never move backwards.</p></div>
      <div class="inv-panel"><h2>Saved privately</h2><p class="inv-muted">Creator details, signatures, source messages, payment records, and generated PDFs are encrypted in this workspace’s database.</p><p class="inv-muted">Your profile does not depend on Instagram being connected. Issued invoices keep the details they were generated with.</p><p class="inv-muted">No invoice is emailed automatically. Download the PDF and share it through your usual channel.</p></div></div>
      <div class="inv-profile-footer"><p id="inv-profile-error" class="inv-error" role="alert"></p><div class="inv-actions">${button('save-profile',billingFromEditor?'Save and return to invoice':'Save billing details','primary')}</div><p class="inv-muted">You can save an incomplete profile, then finish it before generating your first invoice.</p></div></form>`;
  }
  async function saveProfile(){
    if(pendingSignature)await uploadSignature();
    const payload={version:profile.version};
    q('inv-profile-form').querySelectorAll('[data-profile]').forEach(el=>payload[el.dataset.profile]=el.value);
    if(q('inv-configure-series').checked)payload.series={
      fiscal_year:q('inv-series-year').value,next_number:Number(q('inv-series-next').value),confirmed:q('inv-series-confirm').checked
    };
    profile=await api('/api/invoices/profile',json('PUT',payload));
    profileDirty=false;
    toast(profile.missing.length?'Billing details saved. Finish the required fields before generating an invoice.':'Billing details saved. Issued invoices keep their original details.');
  }
  function releaseSignatureUrl(){if(signatureUrl)URL.revokeObjectURL(signatureUrl);signatureUrl='';}
  function stageSignature(file){if(!file)return;if(!['image/png','image/jpeg'].includes(file.type)||file.size>900000){toast('Choose a PNG or JPG image smaller than 900 KB.',true);return;}pendingSignature=file;releaseSignatureUrl();signatureUrl=URL.createObjectURL(file);q('inv-signature-preview').innerHTML=`<img src="${signatureUrl}" alt="Signature selected for review">`;q('inv-signature-preview').classList.add('pending');q('inv-save-signature').disabled=false;profileDirty=true;}
  async function uploadSignature(){if(!pendingSignature)throw Error('Choose a signature image first.');const form=new FormData();form.append('version',String(profile.version));form.append('signature',pendingSignature);const response=await fetch('/api/invoices/profile/signature',{method:'POST',credentials:'same-origin',headers:{'X-CSRF-Token':csrfToken},body:form});const result=await response.json();if(!response.ok)throw Error(result.error||'Signature could not be saved.');profile=result;pendingSignature=null;releaseSignatureUrl();q('inv-signature-preview').innerHTML=`<img src="/api/invoices/profile/signature?v=${profile.version}" alt="Saved creator signature">`;q('inv-signature-preview').classList.remove('pending');q('inv-save-signature').disabled=true;profileDirty=[...q('inv-profile-form').querySelectorAll('[data-profile]')].some(el=>el.value!==(profile[el.dataset.profile]||''))||q('inv-configure-series').checked;toast('Signature saved. Save the creator profile if you also edited its fields.');}

  function ensureDialog(){if(q('inv-action-dialog'))return;const dialog=document.createElement('dialog');dialog.id='inv-action-dialog';dialog.className='inv-dialog';dialog.setAttribute('aria-labelledby','inv-action-title');document.body.append(dialog);}
  function openAction(action,paymentId=''){
    ensureDialog();actionRecord=current();pendingAction=action;pendingPaymentId=uid();reversePaymentId=paymentId;
    const titles={confirm_unpaid:'Confirm this invoice is fully unpaid?',payment:'Record a payment',sent:'Mark this invoice as sent',void:'Void this invoice?',reverse_payment:'Reverse this payment?'};
    let fields='';
    if(action==='confirm_unpaid')fields='<p>Confirm that no cash payment or withholding has been received for this invoice. Its full amount will count toward outstanding balances.</p>';
    if(action==='payment')fields=`<p>${actionRecord.payment_confirmed===false?'Payment history is unconfirmed. Enter payments received; any amount not recorded will be treated as outstanding.':'Outstanding: '+money(actionRecord.balance)+'.'} Enter actual cash and confirmed withholding separately.</p><label for="inv-action-amount">Cash received, INR</label><input id="inv-action-amount" type="number" min="0" step="0.01" value="${(actionRecord.balance/100).toFixed(2)}" required><label for="inv-action-withheld">Withholding, including TDS, INR</label><input id="inv-action-withheld" type="number" min="0" step="0.01" value="0" required><label for="inv-action-date">Payment date</label><input id="inv-action-date" type="date" value="${todayValue}" max="${todayValue}" required><label for="inv-action-reference">Reference or note</label><input id="inv-action-reference" maxlength="200" placeholder="Bank reference or agency confirmation">`;
    if(action==='sent')fields=`<p>This records that you have shared the invoice. JustCreate will not send a message.</p><label for="inv-action-date">Date shared</label><input id="inv-action-date" type="date" value="${todayValue}" max="${todayValue}" required>`;
    if(action==='void')fields='<p>The number stays reserved and the record remains in your history. Recorded payments must be reversed first.</p><label for="inv-action-reason">Reason for voiding</label><textarea id="inv-action-reason" rows="3" maxlength="300" required></textarea>';
    if(action==='reverse_payment')fields='<p>The payment stays in the history and no longer reduces the outstanding amount.</p><label for="inv-action-reason">Reason for reversal</label><textarea id="inv-action-reason" rows="3" maxlength="300" required></textarea>';
    q('inv-action-dialog').innerHTML=`<form id="inv-action-form"><h2 id="inv-action-title">${titles[action]}</h2>${fields}<p id="inv-action-error" class="inv-error" role="alert"></p><div class="inv-actions"><button type="button" class="button secondary" id="inv-action-cancel">Cancel</button><button type="submit" class="button ${action==='void'?'danger':'primary'}" id="inv-action-submit">${action==='confirm_unpaid'?'Confirm unpaid':action==='payment'?'Save payment':action==='sent'?'Mark sent':action==='void'?'Void invoice':'Reverse payment'}</button></div></form>`;
    q('inv-action-cancel').onclick=()=>q('inv-action-dialog').close();q('inv-action-form').onsubmit=submitAction;q('inv-action-dialog').showModal();
  }
  async function submitAction(event){event.preventDefault();if(busy)return;setBusy(true);q('inv-action-error').textContent='';try{const payload={action:pendingAction,version:actionRecord.version};if(pendingAction==='payment')Object.assign(payload,{payment_id:pendingPaymentId,amount:q('inv-action-amount').value,withheld:q('inv-action-withheld').value,date:q('inv-action-date').value,reference:q('inv-action-reference').value});if(pendingAction==='sent')payload.date=q('inv-action-date').value;if(['void','reverse_payment'].includes(pendingAction))payload.reason=q('inv-action-reason').value;if(pendingAction==='reverse_payment')payload.payment_id=reversePaymentId;drafts[active]=await api('/api/invoices/'+actionRecord.id+'/actions',json('POST',payload));q('inv-action-dialog').close();renderEditor();toast('Invoice history updated.');}catch(error){q('inv-action-error').textContent=error.message;}finally{setBusy(false);}}

  async function perform(action,el){
    if(action==='entry-manual'||action==='entry-import'){current().entryMode=action==='entry-import'?'import':'manual';current().reviewOpen=false;renderEditor();return;}
    if(action==='review-invoice'){current().reviewOpen=true;renderEditor();q('view-invoice-editor').scrollIntoView({block:'start'});return;}
    if(action==='edit-details'){current().reviewOpen=false;renderEditor();return;}
    if(action==='preview-toggle'){current().previewOpen=!current().previewOpen;el.setAttribute('aria-expanded',String(current().previewOpen));q('inv-preview-body').classList.toggle('collapsed',!current().previewOpen);return;}
    if(action==='edit-issued'){await getProfile();const row=current();row.beforeEdit=structuredClone(row.data);row.reviewOpen=false;row.editingIssued=true;row.refreshCreator=false;renderEditor();return;}
    if(action==='cancel-edit'){if(dirty&&!window.confirm('Discard these invoice changes?'))return;const row=current();row.data=row.beforeEdit;delete row.beforeEdit;delete row.editingIssued;delete row.refreshCreator;dirty=false;renderEditor();return;}
    if(action==='save-revision'){if(!q('inv-reviewed').checked)throw Error('Check the review confirmation before saving changes.');const row=current();drafts[active]=await api('/api/invoices/'+row.id+'/revise',json('POST',{version:row.version,data:row.data,reviewed:true,use_current_profile:row.refreshCreator,profile_version:profile.version}));dirty=false;renderEditor();toast('Invoice saved. Download the updated PDF to share it.');return;}
    if(action==='extract')return extractInvoice();
    if(action==='apply-extraction')return applyExtraction();
    if(action==='clear-import-file'){current().importFile=null;current().extraction=null;renderEditor();return;}
    if(action==='new')return newInvoice();
    if(action==='open')return openInvoice(el.dataset.id);
    if(action==='ledger'){navigate('invoices');return;}
    if(action==='profile'){navigate('invoice-profile');return;}
    if(action==='resume-invoice'){navigate('invoice-editor');return;}
    if(action==='refresh')return loadLedger();
    if(action==='tab'){active=Number(el.dataset.index);renderEditor();return;}
    if(action==='add-draft'){if(drafts.length>=10)return;const d=blank();d.source=current().data.source;drafts.push(emptyRow(d));active=drafts.length-1;dirty=true;renderEditor();return;}
    if(action==='add-item'){if(current().data.items.length>=20){toast('An invoice can have up to 20 line items.');return;}current().data.items.push({description:'',quantity:1,unit_price:''});dirty=true;renderEditor();return;}
    if(action==='remove-item'){current().data.items.splice(Number(el.dataset.index),1);dirty=true;renderEditor();return;}
    if(action==='save'){await saveDrafts();renderEditor();toast('Invoice drafts saved. No number has been assigned.');return;}
    if(action==='draft-pdf'){await saveDrafts();renderEditor();window.location.assign('/api/invoices/'+current().id+'/pdf');return;}
    if(action==='issue'){if(!q('inv-reviewed').checked)throw Error('Check the review confirmation before generating this invoice.');await saveDrafts();const issued=await api('/api/invoices/'+current().id+'/issue',json('POST',{version:current().version,profile_version:profile.version,reviewed:true}));drafts[active]=issued;dirty=false;renderEditor();toast('Invoice '+issued.number+' generated. Download the PDF to share it.');return;}
    if(action==='duplicate'){if(!window.confirm('Create a new draft from this invoice? It will receive a new number only when generated.'))return;if(dirty)await saveDrafts();const copy=Object.fromEntries(Object.keys(blank()).map(k=>[k,structuredClone(current().data[k])]));drafts=[emptyRow(copy)];active=0;dirty=true;renderEditor();return;}
    if(action==='archive'){if(!window.confirm('Archive this draft? You can restore it from the Archived filter.'))return;if(dirty)await saveDrafts();drafts[active]=await api('/api/invoices/'+current().id+'/actions',json('POST',{action:'archive',version:current().version}));dirty=false;renderEditor();return;}
    if(action==='restore'){drafts[active]=await api('/api/invoices/'+current().id+'/actions',json('POST',{action:'restore',version:current().version}));renderEditor();return;}
    if(['payment','sent','void','reverse-payment','confirm_unpaid'].includes(action)){openAction(action==='reverse-payment'?'reverse_payment':action,el.dataset.payment);return;}
    if(action==='save-profile')return saveProfile();
    if(action==='save-signature')return uploadSignature();
    if(action==='remove-signature'){if(!window.confirm('Remove the signature from future invoices? Issued invoices keep their saved signature.'))return;profile=await api('/api/invoices/profile/signature',json('DELETE',{version:profile.version}));q('inv-signature-preview').textContent='No signature saved';el.remove();toast('Saved signature removed from the profile.');}
  }
  document.addEventListener('click',async event=>{
    const el=event.target.closest('[data-inv]');
    if(!el||busy)return;
    const action=el.dataset.inv;
    const navigation=['new','open','ledger','profile','resume-invoice','tab','add-draft','add-item','remove-item','duplicate'].includes(action);
    if(!navigation)setBusy(true);
    try{await perform(action,el);}
    catch(error){fail(error);return;}
    finally{
      if(!navigation){
        setBusy(false);
        if(q('inv-save-signature'))q('inv-save-signature').disabled=!pendingSignature;
      }
    }
    // Navigate only after a successful save, once the guard permits leaving.
    if(action==='save-profile')navigate(billingFromEditor?'invoice-editor':'invoices');
  });
  document.addEventListener('input',event=>{const el=event.target;if(el.closest('#inv-editor-form'))editInput(el);if(el.id==='inv-import-message'){current().data.source=el.value;current().extraction=null;q('inv-extraction-result').innerHTML='';dirty=true;q('inv-reviewed').checked=false;}if(el.closest('#inv-profile-form'))profileDirty=true;if(el.id==='inv-search'){search=el.value;renderList();}});
  document.addEventListener('toggle',event=>{const key=event.target.dataset?.invPanel;if(key&&event.target.isConnected&&current()){current().panels ||= {};current().panels[key]=event.target.open;}},true);
  document.addEventListener('change',event=>{const el=event.target;if(el.id==='inv-filter'){filter=el.value;renderList();}if(el.id==='inv-configure-series')q('inv-series-fields').hidden=!el.checked;if(el.id==='inv-signature-file')stageSignature(el.files[0]);if(el.id==='inv-import-file')stageInvoiceFile(el.files[0]);});
  document.addEventListener('submit',event=>{if(['inv-editor-form','inv-profile-form'].includes(event.target.id))event.preventDefault();});
  document.addEventListener('paste',event=>{if(busy||!['invoice-profile','invoice-editor'].includes(view))return;const file=[...(event.clipboardData?.items||[])].find(x=>x.type.startsWith('image/'))?.getAsFile();if(file){event.preventDefault();if(view==='invoice-profile')stageSignature(file);else stageInvoiceFile(file);}});
  window.addEventListener('replylane:view',async event=>{
    const next=event.detail,epoch=++loadEpoch;
    const resume=next==='invoice-editor' && billingFromEditor;
    if(loadedView==='invoice-profile' && next!=='invoice-profile'){
      billingFromEditor=false;
      pendingSignature=null;
      releaseSignatureUrl();
      q('view-invoice-profile').replaceChildren();
    }else if(next==='invoice-profile' && loadedView!=='invoice-profile'){
      billingFromEditor=loadedView==='invoice-editor' && Boolean(current());
    }
    loadedView=next;
    try{
      if(next==='invoices')await loadLedger();
      if(next==='invoice-profile'){
        const target=q('view-invoice-profile');
        target.innerHTML=billingBackButton()+'<p role="status">Loading billing details…</p>';
        const latest=await api('/api/invoices/profile');
        if(epoch!==loadEpoch)return;
        profile=latest;todayValue=latest.today;profileDirty=false;
        renderProfile();
      }
      if(next==='invoice-editor'){
        if(!drafts.length){navigate('invoices');return;}
        // Preserve the active draft, selected files and pending import choices in place.
        if(resume && q('inv-editor-form')){
          q('inv-billing-notice').innerHTML=profileNotice();
          q('inv-reviewed').checked=false;
          q('inv-error').textContent='';
          renderPaper();
        }else renderEditor();
      }
    }catch(error){
      if(epoch!==loadEpoch)return;
      const actions=next==='invoice-profile'?billingBackButton()+button('profile','Try again'):button('refresh','Try again');
      q('view-'+next).innerHTML='<div class="inv-note warning">'+esc(error.message)+'</div>'+actions;
    }
  });
})();
