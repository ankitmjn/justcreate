/* Campaign planning reads actual receipts from the existing invoice ledger. */
(() => {
  const q = id => document.getElementById(id);
  const views = ['business', 'business-deal', 'reminders'];
  const call = (path, method, data) => api('/api/business' + path, {method, body: JSON.stringify(data)});
  const money = (amount, currency = 'INR') => {
    try { return new Intl.NumberFormat('en-IN', {style: 'currency', currency}).format((amount || 0) / 100); }
    catch { return currency + ' ' + ((amount || 0) / 100).toFixed(2); }
  };
  const btn = (action, label, extra = '', primary = false) => `<button type="button" class="button ${primary ? 'primary' : 'secondary'}" data-business="${action}" ${extra}>${label}</button>`;
  const nav = (target, label) => `<button type="button" class="button secondary" data-view="${target}">${label}</button>`;
  const field = (key, label, value = '', type = 'text', extra = '') => `<label for="biz-${key}">${label}</label><input id="biz-${key}" name="${key}" type="${type}" value="${esc(value)}" ${extra}>`;
  const select = (key, label, value, options) => `<label for="biz-${key}">${label}</label><select id="biz-${key}" name="${key}">${Object.entries(options).map(([v, l]) => `<option value="${esc(v)}" ${value === v ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select>`;
  const heading = (title, copy, actions = '') => `<div class="brand-heading"><div><p class="eyebrow">Your business</p><h1>${title}</h1><p>${copy}</p></div><div class="brand-actions">${actions}</div></div>`;
  const panel = (title, contents) => `<section class="brand-panel"><h2>${title}</h2>${contents}</section>`;
  const name = d => d.brand || d.subject || d.name || 'Untitled campaign';
  const dates = r => [['Approval', r.plan.approval_due], ['Submission', r.plan.submission_due || r.deal.deadline], ['Publication', r.plan.publication_due]].filter(([, d]) => d).map(([l, d]) => `${l}: ${d}`).join(' · ') || 'Add campaign dates';
  const taskKinds = {gst_return: 'GST return', gst_payment: 'GST payment', tds: 'TDS confirmation', other: 'Other reminder'};
  const dirtyForms = new Set();
  let selected = '', current = null, overview = null, reminders = null, dirty = false, busy = false;
  try { selected=sessionStorage.getItem('justcreate.currentDeal')||''; } catch {}
  let search = '', showClosed = false, reminderFilter = 'all', taskEdit = null, epoch = 0, calcEpoch = 0, calcTimer;

  window.businessCanLeave = next => {
    if (!views.includes(view) || next === view) return true;
    if (busy) { toast('Wait for the current save to finish.'); return false; }
    if (dirty && !confirm('Leave without saving these changes?')) return false;
    dirty = false; dirtyForms.clear();
    return true;
  };
  window.addEventListener('beforeunload', e => { if (dirty) { e.preventDefault(); e.returnValue = ''; } });
  function failure(e) {
    const target = q('business-error');
    if (target) target.textContent = e.message;
    toast(e.message, true);
  }
  function setBusy(value) {
    busy = value;
    document.querySelectorAll('.business-view button, .business-view input, .business-view select, .business-view textarea').forEach(el => el.disabled = value);
    if (!value && q('biz-enabled')) q('biz-enabled').disabled = reminders.sandbox || !reminders.gmail_connected;
  }
  function errorSlot() { return '<p id="business-error" class="form-error" role="alert"></p>'; }
  async function badge() {
    try {
      const response = await api('/api/business/reminders');
      const el = q('business-reminder-count');
      el.textContent = response.unread; el.hidden = !response.unread;
    } catch { /* The active page shows any actionable error. */ }
  }
  function renderOverview() {
    q('view-business').innerHTML = heading('Brand deals', 'Plan your campaigns and keep payments connected to the conversation.') + errorSlot() +
      '<div class="section-tabs"><button data-view="brands">Conversations</button><button class="selected" data-view="business" aria-current="page">Campaign plans</button></div>' +
      `<section class="brand-panel"><div class="business-toolbar"><input id="business-search" type="search" aria-label="Search campaign plans" placeholder="Find a brand or campaign" value="${esc(search)}"><label class="business-check"><input id="business-closed" type="checkbox" ${showClosed ? 'checked' : ''}>Include paid campaigns</label>${btn('refresh', 'Refresh')}</div><div id="business-deals"></div></section>`;
    renderRows();
  }
  function renderRows() {
    const rows = overview.deals.filter(r => (showClosed || r.deal.stage !== 'paid') && name(r.deal).toLowerCase().includes(search.toLowerCase()));
    q('business-deals').innerHTML = rows.length ? `<div class="business-table-scroll"><table class="business-table"><thead><tr><th>Campaign</th><th>Agreed fee</th><th>Expected bank receipt</th><th>Invoice balance</th><th>Next steps</th><th><span class="sr-only">Open</span></th></tr></thead><tbody>${rows.map(r => `<tr><td><strong>${esc(name(r.deal))}</strong><small>${esc(r.deal.stage.replaceAll('_', ' '))}</small></td><td data-label="Agreed fee">${r.deal.value ? esc(money(Number(r.deal.value) * 100, r.deal.currency)) : 'Not set'}</td><td data-label="Expected bank receipt">${r.version && r.forecast ? esc(money(r.forecast.bank_receipt, r.deal.currency)) : 'Set up plan'}<small>${r.warning ? esc(r.warning) : r.version ? 'Planned full payment' : 'Choose fees and tax assumptions'}</small></td><td data-label="Invoice balance">${esc(r.payment_summary.label)}<small>${r.payment_summary.source==='manual'?'Manual tracking':r.payment_summary.balance===null?'Balance unconfirmed':r.actual.count?money(r.payment_summary.balance)+' outstanding':'No issued invoice'}</small></td><td data-label="Next steps"><small>${esc(dates(r))}</small></td><td>${btn('open', 'Plan campaign', `data-id="${esc(r.deal.id)}"`)}</td></tr>`).join('')}</tbody></table></div>` : '<div class="brand-empty"><h2>No campaign plans yet</h2><p>Save a partnership in Brand deals, then plan its fees, dates and payments here.</p>' + nav('brands', 'Open brand deals') + '</div>';
  }
  async function openDeal(id) {
    if (busy) return;
    if (window.dealWorkspaceCanLeave && !window.dealWorkspaceCanLeave('business-deal')) return;
    if (dirty && !confirm('Leave without saving these changes?')) return;
    dirty = false; dirtyForms.clear(); selected = id;
    navigate('business-deal');
  }
  window.businessOpenDeal = openDeal;
  function breakdown(f, currency) {
    if (!f) return '<p class="brand-note warning">Review the fee settings to calculate this plan.</p>';
    return `<dl class="business-breakdown">${[
      ['Agreed fee before GST', f.gross], ['Agency fee', f.agency], ['Invoice fee before GST', f.invoice_base],
      ['Expected TDS', f.tds], ['GST charged', f.gst], ['Expected invoice total', f.invoice_total],
      ['Expected bank receipt', f.bank_receipt], ['After GST reserve and agency fee', f.after_gst_and_agency]
    ].map(([label, value], i) => `<div class="${i === 6 ? 'business-net' : ''}"><dt>${label}</dt><dd>${esc(money(value, currency))}</dd></div>`).join('')}</dl><p class="brand-muted">This is a forecast using your selected terms. TDS excludes GST. The final line reserves GST and accounts for any agency fee paid separately.</p>`;
  }
  function renderPlan() {
    const {deal: d, plan: p, actual: a} = current;
    const linked = new Set(current.invoices.map(i => i.id));
    const options = [...new Map([...current.available_invoices, ...current.invoices].map(i => [i.id, i])).values()];
    q('view-business-deal').innerHTML = window.dealWorkspaceHeader(d, 'plan', btn('reload', 'Refresh deal'), current.payment_summary) + errorSlot() +
      paymentSummaryHtml(current.payment_summary) +
      (d.dismissed_at ? '<p class="brand-note warning">This conversation is removed from the board. Campaign reminders resume when it is restored.</p>' : '') +
      `<form id="business-plan-form"><div class="business-plan-grid"><div>` + panel('Campaign milestones',
        select('approval_status', 'Brand approval', p.approval_status, {not_required: 'Not required', pending: 'Awaiting approval', submitted: 'Submitted for approval', changes: 'Changes requested', approved: 'Approved'}) +
        field('approval_due', 'Approval due', p.approval_due, 'date') +
        `<div class="brand-fields"><div>${field('submission_due', 'Content submission due', p.submission_due || d.deadline, 'date')}</div><div>${field('submitted_on', 'Actually submitted on', p.submitted_on, 'date')}</div><div>${field('publication_due', 'Planned publication', p.publication_due, 'date')}</div><div>${field('published_on', 'Actually published on', p.published_on, 'date')}</div></div>` +
        field('publication_url', 'Published post link', p.publication_url, 'url', 'maxlength="2000" placeholder="https://www.instagram.com/..."') +
        `<p class="brand-muted">Actual dates complete the related reminder. The conversation’s pipeline stage remains under your control.</p>`) +
      panel('Payment and TDS follow up',
        field('payment_due', 'Expected payment date before invoicing', p.payment_due, 'date') +
        `<p class="brand-muted">Once an issued invoice is linked, its own due date and recorded balance drive payment reminders.</p>` +
        select('tds_status', 'TDS confirmation', p.tds_status, {not_expected: 'Not expected', pending: 'Confirmation pending', confirmed: 'Confirmed in tax records'}) +
        field('tds_due', 'TDS confirmation follow up date', p.tds_due, 'date') +
        `<label for="biz-notes">Private plan notes</label><textarea id="biz-notes" name="notes" rows="3" maxlength="3000">${esc(p.notes)}</textarea>`) +
      '<details class="deal-financial-options"><summary>Agency fees and tax assumptions</summary>' + panel('Commercial terms',
        `<input type="hidden" name="value" value="${esc(d.value)}"><input type="hidden" name="currency" value="${esc(d.currency)}"><p class="deal-term-summary"><strong>${d.value?esc(money(Number(d.value)*100,d.currency)):'Fee to agree'}</strong></p><button type="button" class="button secondary" data-deal-tab="agreement" data-id="${esc(d.id)}">Review agreement</button>` +
        `<div class="brand-fields"><div>${select('agency_mode', 'Agency fee', p.agency_mode, {none: 'No agency fee', percent: 'Percentage of fee before GST', fixed: 'Fixed amount'})}</div><div>${field('agency_value', 'Agency rate or fixed amount', p.agency_value, 'number', 'min="0" step="0.01" required')}</div></div>` +
        select('agency_treatment', 'How the agency fee is handled', p.agency_treatment, {before_invoice: 'Deducted before I invoice', separate_expense: 'I invoice the full fee and pay the agency separately'}) +
        `<div class="brand-fields"><div>${field('tds_rate', 'Expected TDS rate, percent', p.tds_rate, 'number', 'min="0" max="100" step="0.01" required')}</div><div>${select('tds_base', 'TDS calculation base', p.tds_base, {invoice: 'My invoice fee, excluding GST', gross: 'Full agreed fee, excluding GST'})}</div></div>` +
        field('gst_rate', 'GST rate, percent', p.gst_rate, 'number', 'min="0" max="100" step="0.01" required') +
        `<label class="business-check"><input name="gst_inclusive" type="checkbox" ${p.gst_inclusive ? 'checked' : ''}>The agreed amount already includes GST</label><p class="brand-muted">Enter the rates and fee arrangement that apply to this campaign. Saving a plan does not change issued invoices.</p>`) + '</details>' +
      `</div><aside>` + panel('Expected payment breakdown', `<div id="business-calculation" aria-live="polite">${breakdown(current.forecast, d.currency)}</div><p id="business-calc-error" class="form-error" role="alert">${esc(current.warning)}</p>`) +
      panel('Connected invoices', `<p class="brand-muted">Link each invoice to one campaign. Existing receipts and reversals appear here automatically. Invoices are currently in INR.</p><div class="business-invoice-options">${options.length ? options.map(i => `<label class="business-check"><input type="checkbox" name="invoice_ids" value="${esc(i.id)}" ${linked.has(i.id) ? 'checked' : ''}><span><strong>${esc(i.number || 'Draft invoice')}</strong><span>${esc(i.campaign || i.client_name)} · ${money(i.totals.total)}</span><small>${esc(i.status.replaceAll('_', ' '))} · ${esc(i.invoice_date || 'Date not set')}${i.due_date ? ' · Due ' + esc(i.due_date) : ''}</small></span></label>`).join('') : '<p class="brand-muted">Create an invoice first, then link it here.</p>'}</div>` +
        `<dl class="business-breakdown"><div><dt>Recorded cash</dt><dd>${money(a.cash)}</dd></div><div><dt>Recorded withholding</dt><dd>${money(a.withheld)}</dd></div><div><dt>Confirmed invoice balance</dt><dd>${money(a.balance)}</dd></div></dl>` +
        (a.unconfirmed ? `<p class="brand-note warning">${a.unconfirmed} invoices still need payment confirmation.</p>` : '') +
        `<div class="brand-actions">${current.invoices.map(i => btn('invoice', 'Open ' + esc(i.number || 'draft'), `data-id="${esc(i.id)}"`)).join('')}${nav('invoices', 'All invoices')}</div>`) +
      `</aside></div><div class="business-save-bar"><span id="business-save-status">${current.version ? 'Saved campaign plan' : 'New campaign plan'}</span><button class="button primary" type="submit">Save campaign plan</button></div></form>`;
  }
  function planPayload() {
    const form = new FormData(q('business-plan-form'));
    const plan = Object.fromEntries(form); delete plan.invoice_ids; delete plan.value; delete plan.currency;
    plan.gst_inclusive = form.has('gst_inclusive');
    return {version: current.version, deal_version: current.deal.version, value: form.get('value'), currency: form.get('currency').toUpperCase(), invoice_ids: form.getAll('invoice_ids'), plan};
  }
  function calculate() {
    clearTimeout(calcTimer); const requestEpoch = ++calcEpoch;
    calcTimer = setTimeout(async () => {
      if (view !== 'business-deal' || !q('business-plan-form')) return;
      const payload = planPayload();
      try {
        const result = await call('/calculate', 'POST', payload);
        if (requestEpoch !== calcEpoch || view !== 'business-deal') return;
        q('business-calculation').innerHTML = breakdown(result.forecast, payload.currency);
        q('business-calc-error').textContent = '';
      } catch (e) { if (requestEpoch === calcEpoch && view === 'business-deal') q('business-calc-error').textContent = e.message; }
    }, 250);
  }
  function renderReminders() {
    const p = reminders.preferences;
    const accounts = reminders.gmail_accounts || [];
    const chooseAccount = accounts.length > 1 || (accounts.length && reminders.account_changed);
    const recipient = chooseAccount
      ? select('account', 'Send reminders to', reminders.account_changed ? '' : reminders.gmail_account,
          Object.fromEntries([...(reminders.account_changed ? [['', 'Choose a Gmail account']] : []), ...accounts.map(a => [a, a])]))
      : `<p class="business-recipient">${esc(reminders.gmail_account || 'Connect Gmail in Inbox connections')}</p>`;
    q('view-reminders').innerHTML = heading('Reminders', 'Payments, campaign dates and tax follow ups, in one place. Dates and digest times use India Standard Time.', nav('home', 'Home') + btn('refresh', 'Refresh')) + errorSlot() +
      (reminders.error ? `<p class="brand-note warning">${esc(reminders.error)}</p>` : '') +
      `<div class="business-reminders-grid"><div>` + panel('Your reminder centre',
        `<div class="business-toolbar"><select id="business-reminder-filter" aria-label="Filter reminders">${Object.entries({all: 'All reminders', unread: 'Unread', overdue: 'Overdue', payment: 'Payments', campaign: 'Campaigns', tax: 'Tax and TDS'}).map(([v, l]) => `<option value="${v}" ${reminderFilter === v ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select>${btn('read-all', 'Mark all read')}</div><div id="business-notifications"></div>`) +
      panel('Tax dates and other reminders', `<p class="brand-muted">Add the GST return, GST payment or other dates that apply to you. Completed items can be reopened.</p><div id="business-tasks">${reminders.tasks.length ? reminders.tasks.map(t => `<article class="business-task"><div><strong>${esc(t.title)}</strong><small>${esc(taskKinds[t.kind])} · ${esc(t.due)} · ${t.completed ? 'Completed' : 'Open'}</small></div><div class="brand-actions">${btn('edit-task', 'Edit', `data-id="${esc(t.id)}"`)}${btn('toggle-task', t.completed ? 'Reopen' : 'Complete', `data-id="${esc(t.id)}"`)}</div></article>`).join('') : '<p class="brand-muted">No custom reminders yet.</p>'}</div><div id="business-task-editor"></div>`) +
      `</div><aside>` + panel('A daily email to yourself',
        `<p class="brand-muted">Your daily digest includes campaign names and outstanding amounts.</p>` +
        (reminders.account_changed ? '<p class="brand-note warning">Your reminder address is disconnected. Reconnect it or choose another address and save.</p>' : '') +
        (reminders.sandbox ? '<p class="brand-note">Email delivery is disabled in the sandbox. You can preview the digest below.</p>' : '') +
        `<form id="business-preferences-form">${recipient}<label class="business-check"><input id="biz-enabled" name="enabled" type="checkbox" ${p.enabled ? 'checked' : ''} ${reminders.sandbox || !reminders.gmail_connected ? 'disabled' : ''}>Email me a daily reminder digest</label>` +
        select('hour', 'Send at, India Standard Time', String(p.hour), Object.fromEntries(Array.from({length: 24}, (_, h) => [h, String(h).padStart(2, '0') + ':00']))) +
        field('lead_days', 'Remind me this many days before a deadline', p.lead_days, 'number', 'min="1" max="30" step="1" required') +
        `<p class="brand-muted">Overdue items stay visible until resolved or snoozed. Read items can still appear in the daily digest.</p><div class="brand-actions"><button class="button primary" type="submit">Save reminder settings</button>${btn('digest-preview', 'Preview email')}</div></form>` +
        (reminders.last_digest ? `<p class="brand-muted">Last attempt: ${esc(reminders.last_digest.day)} · ${esc(reminders.last_digest.status)}. ${esc(reminders.last_digest.detail)}</p>` : '') +
        `<div id="business-digest-preview"></div>`) + `</aside></div>`;
    taskForm(); renderNotifications();
  }
  function taskForm() {
    const t = taskEdit || {title: '', kind: 'other', due: '', notes: ''};
    q('business-task-editor').innerHTML = `<form id="business-task-form"><h3>${taskEdit ? 'Edit reminder' : 'Add a reminder'}</h3>${field('task_title', 'Reminder title', t.title, 'text', 'maxlength="180" required')}${select('task_kind', 'Reminder type', t.kind, taskKinds)}${field('task_due', 'Confirmed due date', t.due, 'date', 'required')}<label for="biz-task_notes">Notes, optional</label><textarea id="biz-task_notes" name="task_notes" maxlength="1000" rows="2">${esc(t.notes)}</textarea><div class="brand-actions"><button class="button primary" type="submit">${taskEdit ? 'Save reminder' : 'Add reminder'}</button>${taskEdit ? btn('cancel-task', 'Cancel edit') : ''}</div></form>`;
  }
  function renderNotifications() {
    const notes = reminders.notifications.filter(n => reminderFilter === 'all' || reminderFilter === 'unread' && !n.read || reminderFilter === 'overdue' && n.phase === 'overdue' || reminderFilter === n.kind || reminderFilter === 'tax' && ['tax', 'tds'].includes(n.kind));
    q('business-notifications').innerHTML = notes.length ? notes.map(n => `<article class="business-notification ${n.phase} ${n.read ? 'read' : ''}"><div class="business-notification-title"><strong>${esc(n.title)}</strong><span class="business-phase">${n.phase === 'overdue' ? 'Overdue' : n.phase === 'today' ? 'Due today' : 'Upcoming'}</span></div><p>${esc(n.detail)}</p><small>Due ${esc(n.due)}${n.read ? ' · Read' : ' · Unread'}</small><div class="brand-actions">${btn('reminder-open', 'Open', `data-id="${n.id}"`)}${btn(n.read ? 'unread' : 'read', n.read ? 'Mark unread' : 'Mark read', `data-id="${n.id}"`)}${btn('snooze', 'Snooze one day', `data-id="${n.id}"`)}</div></article>`).join('') : '<div class="brand-empty"><h3>You’re up to date.</h3><p>No reminders match this view. Add dates to a campaign or create a reminder below.</p></div>';
  }
  async function refreshCurrent() {
    if (dirty && !confirm('Reload and discard unsaved changes?')) return;
    dirty = false; dirtyForms.clear();
    if (view === 'business') { overview = await api('/api/business'); renderOverview(); }
    if (view === 'business-deal') { current = await api('/api/business/deals/' + selected); renderPlan(); }
    if (view === 'reminders') { reminders = await api('/api/business/reminders'); renderReminders(); }
    await badge();
  }
  document.addEventListener('click', async e => {
    const el = e.target.closest('[data-business]'); if (!el || busy) return;
    const action = el.dataset.business, id = el.dataset.id;
    try {
      if (action === 'open') return await openDeal(id);
      if (['refresh', 'reload'].includes(action)) return await refreshCurrent();
      if (action === 'invoice') { if (window.businessCanLeave('invoice-editor')) await window.invoiceOpen(id); return; }
      if (action === 'conversation') { if (window.businessCanLeave('brand-detail')) await window.brandOpenDeal(selected); return; }
      if (action === 'reminder-open') {
        const n = reminders.notifications.find(x => x.id === id);
        if (!n) return;
        if (n.invoice_id) { if (window.businessCanLeave('invoice-editor')) await window.invoiceOpen(n.invoice_id); }
        else if (n.deal_id) await openDeal(n.deal_id);
        else { taskEdit = reminders.tasks.find(t => t.id === n.task_id); taskForm(); q('business-task-editor').scrollIntoView({block: 'center'}); }
        return;
      }
      if (action === 'digest-preview') {
        const result = await api('/api/business/digest-preview');
        q('business-digest-preview').innerHTML = `<h3>Email preview</h3><p>${esc((q('biz-account')?.value ?? reminders.gmail_account) || 'No mailbox selected')}</p><strong>${esc(result.subject)}</strong><pre>${esc(result.body)}</pre><p class="brand-muted">Preview only. This does not send an email.</p>`;
        return;
      }
      if (action === 'edit-task') { if (dirtyForms.has('business-task-form') && !confirm('Discard the unsaved reminder?')) return; dirtyForms.delete('business-task-form'); dirty = !!dirtyForms.size; taskEdit = reminders.tasks.find(t => t.id === id); taskForm(); return; }
      if (action === 'cancel-task') { if (dirtyForms.has('business-task-form') && !confirm('Discard the unsaved reminder?')) return; dirtyForms.delete('business-task-form'); dirty = !!dirtyForms.size; taskEdit = null; taskForm(); return; }
      if (dirty) { toast('Save your current changes before updating reminders.'); return; }
      setBusy(true);
      if (['read', 'unread', 'snooze', 'read-all'].includes(action)) {
        const ids = action === 'read-all' ? reminders.notifications.map(n => n.id) : [id];
        if (ids.length) await call('/reminders/actions', 'POST', {ids, action: action === 'read-all' ? 'read' : action, days: 1});
      }
      if (action === 'toggle-task') {
        const t = reminders.tasks.find(t => t.id === id);
        await call('/tasks/' + id, 'PUT', {...t, completed: !t.completed});
      }
      reminders = await api('/api/business/reminders'); renderReminders(); await badge();
    } catch (error) { failure(error); } finally { setBusy(false); }
  });
  document.addEventListener('input', e => {
    if (e.target.closest('#business-plan-form, #business-task-form, #business-preferences-form')) {
      dirty = true; dirtyForms.add(e.target.closest('form').id);
      if (q('business-save-status')) q('business-save-status').textContent = 'Unsaved changes';
      if (e.target.closest('#business-plan-form')) calculate();
    }
    if (e.target.id === 'business-search') { search = e.target.value; renderRows(); }
  });
  document.addEventListener('change', e => {
    if (e.target.closest('#business-plan-form, #business-task-form, #business-preferences-form')) {
      dirty = true; dirtyForms.add(e.target.closest('form').id); if (q('business-save-status')) q('business-save-status').textContent = 'Unsaved changes'; if (e.target.closest('#business-plan-form')) calculate();
    }
    if (e.target.id === 'business-closed') { showClosed = e.target.checked; renderRows(); }
    if (e.target.id === 'business-reminder-filter') { reminderFilter = e.target.value; renderNotifications(); }
  });
  document.addEventListener('submit', async e => {
    if (!['business-plan-form', 'business-task-form', 'business-preferences-form'].includes(e.target.id)) return;
    e.preventDefault(); if (busy) return;
    // Read before disabling controls, so FormData includes every value.
    const payload = e.target.id === 'business-plan-form' ? planPayload() : Object.fromEntries(new FormData(e.target));
    const savedForm = e.target.id;
    const pendingForms = [...dirtyForms].filter(id => id !== savedForm).map(id => ({id, values: [...q(id).elements].filter(el => el.name).map(el => ({name: el.name, value: el.value, checked: el.checked}))}));
    try {
      setBusy(true); ++calcEpoch; clearTimeout(calcTimer);
      if (e.target.id === 'business-plan-form') {
        current = await call('/deals/' + selected, 'PUT', payload); dirty = false; renderPlan(); toast('Campaign plan saved.');
      } else if (e.target.id === 'business-task-form') {
        await call('/tasks/' + (taskEdit?.id || crypto.randomUUID()), 'PUT', {version: taskEdit?.version || 0, title: payload.task_title, kind: payload.task_kind, due: payload.task_due, notes: payload.task_notes, completed: taskEdit?.completed || false});
        dirty = false; taskEdit = null; reminders = await api('/api/business/reminders'); renderReminders(); toast('Reminder saved.');
      } else {
        await call('/preferences', 'PUT', {version: reminders.preferences.version, enabled: payload.enabled === 'on', account: payload.account ?? reminders.gmail_account, hour: Number(payload.hour), lead_days: Number(payload.lead_days)});
        dirty = false; reminders = await api('/api/business/reminders'); renderReminders(); toast('Reminder settings saved.');
      }
      dirtyForms.delete(savedForm);
      for (const pending of pendingForms) {
        for (const item of pending.values) {
          const el = q(pending.id)?.elements.namedItem(item.name);
          if (el) { el.value = item.value; if (el.type === 'checkbox') el.checked = item.checked; }
        }
      }
      dirty = !!dirtyForms.size;
      await badge();
    } catch (error) { failure(error); } finally { setBusy(false); }
  });
  document.querySelector('main').insertAdjacentHTML('beforeend', views.map(v => `<section id="view-${v}" class="view brand-view business-view" hidden></section>`).join(''));
  window.addEventListener('replylane:view', async e => {
    const next = e.detail, token = ++epoch; ++calcEpoch; clearTimeout(calcTimer);
    if (next === 'business') { navigate('brands'); return; }
    if (!views.includes(next)) { badge(); return; }
    q('breadcrumb-current').textContent = {business: 'Campaign plans', 'business-deal': 'Deal workspace', reminders: 'Reminders'}[next];
    if (next === 'business-deal') {
      document.querySelectorAll('.nav-item').forEach(n => { const active = n.dataset.view === 'brands'; n.classList.toggle('active', active); if (active) n.setAttribute('aria-current', 'page'); else n.removeAttribute('aria-current'); });
      if (!selected) { navigate('business'); return; }
    }
    q('view-' + next).innerHTML = '<p class="brand-loading" role="status">Loading your business workspace…</p>';
    try {
      const result = await api('/api/business' + (next === 'business' ? '' : next === 'reminders' ? '/reminders' : '/deals/' + selected));
      if (token !== epoch || view !== next) return;
      dirty = false; dirtyForms.clear();
      if (next === 'business') { overview = result; renderOverview(); }
      else if (next === 'business-deal') { current = result; renderPlan(); }
      else { reminders = result; taskEdit = null; renderReminders(); }
      badge();
    } catch (error) { if (token === epoch) { q('view-' + next).innerHTML = errorSlot() + btn('refresh', 'Try again'); failure(error); } }
  });
})();
