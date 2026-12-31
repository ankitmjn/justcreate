const $ = selector => document.querySelector(selector);
const $$ = selector => [...document.querySelectorAll(selector)];
const paths = {
  business: '<path d="M4 3v17h17M8 16v-5M13 16V7M18 16V4"/>',
  reminder: '<path d="M6 9a6 6 0 0 1 12 0v5l2 3H4l2-3V9M10 21h4"/>',
  brand: '<rect x="3" y="7" width="18" height="14" rx="2"/><path d="M8 7V4h8v3M3 12h18M10 12v3h4v-3"/>',
  invoice: '<path d="M6 3h9l4 4v14H6V3Z"/><path d="M14 3v5h5M9 12h7M9 16h7"/>',
  profile: '<circle cx="12" cy="8" r="4"/><path d="M4 21v-3a8 8 0 0 1 16 0v3"/>',
  flow: '<rect x="3" y="3" width="6" height="6" rx="1.5"/><rect x="15" y="15" width="6" height="6" rx="1.5"/><path d="M9 6h6a3 3 0 0 1 3 3v6M14 12l4 3 3-4"/>',
  activity: '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
  link: '<path d="m10 14 4-4M8 16l-2 2a4.2 4.2 0 0 1-6-6l5-5a4.2 4.2 0 0 1 6 0M16 8l2-2a4.2 4.2 0 0 1 6 6l-5 5a4.2 4.2 0 0 1-6 0" transform="translate(1 0) scale(.9)"/>',
  send: '<path d="m21 3-7 18-4-7-7-4L21 3ZM10 14 21 3"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  shield: '<path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6l8-3Z"/><path d="m8 12 3 3 5-6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  refresh: '<path d="M20 7v5h-5M4 17v-5h5"/><path d="M6 6a8 8 0 0 1 13 2l1 4M4 12l1 4a8 8 0 0 0 13 2"/>',
  flask: '<path d="M9 3h6M10 3v6l-6 9a2 2 0 0 0 2 3h12a2 2 0 0 0 2-3l-6-9V3M7 15h10"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7v.1"/>',
  instagram: '<rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4"/><path d="M17.5 6.5h.01"/>',
  check: '<path d="m5 12 4 4L19 6"/>',
};
const icon = name => `<svg viewBox="0 0 24 24" aria-hidden="true">${paths[name] || paths.flow}</svg>`;
const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const imageUrl = url => postThumbnails.url(url);
const brief = (text, max = 65) => text.length > max ? text.slice(0, max) + '…' : text;
const relative = stamp => {
  if (!stamp) return 'Not yet';
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - stamp));
  if (seconds < 60) return 'Just now';
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
  return new Date(stamp * 1000).toLocaleDateString(undefined, {month:'short', day:'numeric'});
};
let csrfToken = '', state = null, view = 'home', selectedPost = '', matchMode = 'keywords', creatorWorkspace = null;
let activityFilter = 'all', testMediaId = '', testEventId = '', toastTimer, loadingState = false;
let publicPreviewIndex = 0, testTrigger = 'comment';
let deleteRuleId = '', deletingAutomation = false;
let duplicateSourceId = '', savingAutomation = false;
let duplicatePosts = new Set();
let postOptionsMarkup = '';
let refreshingPosts = null;
const postThumbnails = window.createPostThumbnails({
  canRefresh: () => !$('#workspace').hidden && state?.mode === 'live' && state?.account?.status === 'connected',
  refresh: () => refreshPosts(),
});

function hydrateIcons() { $$('[data-icon]').forEach(node => { node.innerHTML = icon(node.dataset.icon); }); }
function toast(message, error = false) {
  const node = $('#toast'); node.textContent = message; node.classList.toggle('error', error); node.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => node.hidden = true, 5000);
}
async function api(path, options = {}) {
  const response = await fetch(path, {credentials:'same-origin', ...options, headers:{'Content-Type':'application/json','X-CSRF-Token':csrfToken,...options.headers}});
  const result = await response.json().catch(() => ({error:'The server did not return a readable response.'}));
  if (!response.ok) {
    if (response.status === 401 && path !== '/api/login') {
      if (creatorWorkspace || result.redirect === '/beta') { window.location.assign('/beta'); }
      $('#workspace').hidden = true; $('#login-view').hidden = false;
    }
    throw new Error(result.error || 'Something went wrong. Please try again.');
  }
  return result;
}
async function refresh() {
  if (loadingState) return loadingState;
  loadingState = (async () => { state = await api('/api/state'); render(); })();
  try { await loadingState; } finally { loadingState = false; }
}
async function refreshPosts() {
  if (refreshingPosts) return refreshingPosts;
  refreshingPosts = (async () => {
    await api('/api/media/refresh', {method:'POST', body:'{}'});
    postThumbnails.retry();
    postOptionsMarkup = '';
    if (loadingState) await loadingState;
    await refresh();
  })();
  try { await refreshingPosts; } finally { refreshingPosts = null; }
}
function navigate(next) {
  if (!['home','settings','notifications','automations','activity','connection','builder','invoices','invoice-editor','invoice-profile','brands','brand-detail','brands-connections','media-kit','business','business-deal','reminders','deal-workspace','reel-script'].includes(next)) next = 'home';
  if (!builderCanLeave(next)) return false;
  if (window.invoiceCanLeave && !window.invoiceCanLeave(next)) return false;
  if (window.brandCanLeave && !window.brandCanLeave(next)) return false;
  if (window.mediaKitCanLeave && !window.mediaKitCanLeave(next)) return false;
  if (window.businessCanLeave && !window.businessCanLeave(next)) return false;
  if (window.dealWorkspaceCanLeave && !window.dealWorkspaceCanLeave(next)) return false;
  if (window.reelCanLeave && !window.reelCanLeave(next)) return false;
  view = next;
  $$('.view').forEach(node => node.hidden = node.id !== 'view-' + next);
  $$('.nav-item').forEach(node => { const active = node.dataset.view === ({notifications:'settings',builder:'automations',activity:'automations','invoice-editor':'invoices','invoice-profile':'invoices',connection:'settings','brand-detail':'brands','brands-connections':'settings',business:'brands','business-deal':'brands','deal-workspace':'brands','reel-script':'brands',reminders:'home'}[next] || next); node.classList.toggle('active', active); if (active) node.setAttribute('aria-current','page'); else node.removeAttribute('aria-current'); });
  $('#breadcrumb-current').textContent = {home:'Home',settings:'Settings',notifications:'Install & notifications',automations:'Automations',activity:'Activity',connection:'Instagram connection',builder:'New automation',invoices:'Invoices','invoice-editor':'Invoice details','invoice-profile':'Billing details',brands:'Brand deals','brand-detail':'Campaign conversation','brands-connections':'Inbox connections','media-kit':'Media kit',business:'Campaign plans','business-deal':'Deal workspace','deal-workspace':'Deal workspace','reel-script':'Reel script',reminders:'Reminders'}[next];
  if (next === 'builder') $('#breadcrumb-current').textContent = $('#builder-title').textContent;
  document.title = $('#breadcrumb-current').textContent + ' · JustCreate';
  history.replaceState(null, '', '#' + (next === 'builder' ? 'automations' : next));
  window.scrollTo({top:0,behavior:'instant'});
  document.querySelector('.sidebar').classList.remove('menu-open');
  $('#mobile-menu').setAttribute('aria-expanded', 'false');
  window.dispatchEvent(new CustomEvent('replylane:view', {detail:next}));
  return true;
}
function paymentSummaryHtml(summary) {
  if (!summary) return '';
  const amount = value => new Intl.NumberFormat('en-IN', {style:'currency',currency:summary.currency}).format(value / 100);
  const manual = summary.source === 'manual';
  const label = manual && summary.status === 'not_agreed' ? 'No payment recorded' : summary.label;
  const detail = manual ? 'Manual tracking. Link an invoice to track recorded payments here.' : summary.status === 'not_invoiced' ? 'Linked drafts and void invoices do not count as payments.' : summary.balance === null ? 'Confirm the payment history of your linked invoices.' : `${amount(summary.balance)} outstanding · ${amount(summary.cash)} cash received`;
  return `<div class="payment-summary"><strong>${esc(label)}${summary.overdue?' · Overdue':''}</strong><small>${esc(detail)}</small>${!manual?'<small>From linked invoices. Record or reverse payments on the invoice.</small>':''}</div>`;
}

function statusLabel(status) {
  return ({accepted:state?.mode === 'sandbox' ? 'Simulated' : 'Accepted by Instagram', waiting:'Waiting for person', queued:'Queued',retry:'Waiting to retry',sending:'Sending',skipped:'Skipped',failed:'Failed',blocked:'Reconnect needed',unknown:'Check result',resolved:'Reviewed',active:'Active',paused:'Paused',connected:'Connected',needs_attention:'Needs attention'})[status] || status;
}
function badge(status) { return `<span class="status ${esc(status)}">${esc(statusLabel(status))}</span>`; }
function render() {
  if (!state) return;
  const sandbox = state.mode === 'sandbox', counts = state.counts;
  const active = state.rules.filter(rule => rule.active).length;
  const attention = ['failed','blocked','unknown'].reduce((sum,key) => sum + (counts[key] || 0) + (state.public_reply_counts[key] || 0), 0);
  $('#mode-badge').textContent = sandbox ? 'Sandbox' : 'Live workspace';
  $('#mode-badge').classList.toggle('live', !sandbox);
  $('#mode-banner').hidden = !sandbox;
  $('#account-name').textContent = state.account ? '@' + state.account.username : 'Your studio';
  $$('.avatar').forEach(node => node.textContent = (state.account?.username || 'Your studio').charAt(0).toUpperCase());
  $('#nav-rule-count').textContent = state.rules.length;
  $('#attention-count').textContent = attention; $('#attention-count').hidden = !attention;
  $('#stat-active').textContent = active;
  const replies = state.reply_counts || {};
  $('#stat-opening').textContent = (replies.opening_accepted || 0).toLocaleString();
  $('#stat-awaiting').textContent = (replies.awaiting_follow_or_tap || 0).toLocaleString();
  $('#stat-accepted').textContent = (replies.final_accepted ?? counts.accepted ?? 0).toLocaleString();
  $('#stat-queued').textContent = ['queued','retry','sending'].reduce((sum,key) => sum + (counts[key] || 0) + (state.public_reply_counts[key] || 0),0).toLocaleString();
  $('#stat-opening-label').textContent = sandbox ? 'Opening messages simulated' : 'Opening messages accepted';
  $('#stat-replies-label').textContent = sandbox ? 'Final replies simulated' : 'Final replies accepted';
  $('#stat-replies-foot').textContent = sandbox ? 'Test replies, with no live messages' : 'Acceptance does not confirm delivery';
  $('#reply-metrics-note').textContent = 'Counts are per conversation. Opening totals include completed flows. ' + (sandbox ? 'Sandbox messages are simulated, never sent.' : 'Acceptance does not confirm delivery.');
  $('#rule-count').textContent = state.rules.length;
  const cooldown = state.health.meta_cooldown;
  const backlog = state.health.delivery_backlog || {};
  const oldestWait = backlog.oldest_pending_at ? Math.max(0, Date.now()/1000 - backlog.oldest_pending_at) : 0;
  const coolingDown = cooldown?.until > Date.now()/1000;
  const delayed = (backlog.pending_dm_jobs > 0 && (coolingDown || oldestWait >= 60)) || (coolingDown && ['queued','retry'].some(key => state.public_reply_counts[key] > 0));
  const workerAlive = state.health.worker_heartbeat && Date.now()/1000 - state.health.worker_heartbeat < 30;
  $('#worker-status').textContent = !workerAlive ? '○ Check automation status' : delayed ? '○ Replies delayed' : '● Automations online';
  const cooldownText = cooldown?.until > Date.now()/1000 ? (cooldown.proactive ? 'Some Instagram requests are temporarily paused. They will retry after ' : 'Instagram limited requests. Queued replies will try again after ') + new Date(cooldown.until * 1000).toLocaleTimeString([], {hour:'numeric',minute:'2-digit'}) + '. Failed replies remain stopped.' : '';
  const backlogText = delayed && backlog.pending_dm_jobs > 0 ? `${backlog.pending_dm_jobs.toLocaleString()} DM ${backlog.pending_dm_jobs === 1 ? 'reply is' : 'replies are'} queued. Oldest request: ${Math.max(1, Math.floor(oldestWait/60))} min ago.` : '';
  const warning = [cooldownText, backlogText].filter(Boolean).join(' ') || (state.account?.status === 'needs_attention' ? state.account.detail : state.health.reconcile_warning || state.health.follow_recovery_warning || state.health.health_warning || state.health.worker_error || state.health.connection_error);
  $('#health-alert').hidden = !warning;
  if (warning) $('#health-alert').textContent = warning;
  $('#require-follow').disabled = state.mode === 'live' && !state.connection.follow_ready;
  $('#follow-setup-hint').hidden = !$('#require-follow').disabled;
  $('#dm-share-enabled').disabled = state.mode === 'live' && !state.connection.follow_ready;
  $('#dm-share-setup-hint').hidden = !$('#dm-share-enabled').disabled;
  renderAutomations(); renderActivity(); renderConnection(); updateTestResult();
  if (view === 'builder') { renderPostOptions(); updatePreview(); }
}
function automationReplyCounts(rule) {
  const counts = rule.reply_counts || {}, sandbox = state.mode === 'sandbox';
  const metrics = [
    [sandbox ? 'Opening messages simulated' : 'Opening messages accepted', counts.opening_accepted || 0],
    ['Awaiting follow or tap', counts.awaiting_follow_or_tap || 0],
    [sandbox ? 'Final replies simulated' : 'Final replies accepted', counts.final_accepted ?? rule.accepted ?? 0],
  ];
  return `<dl class="automation-reply-counts">${metrics.map(([label, count]) => `<div><dt>${label}</dt><dd>${count.toLocaleString()}</dd></div>`).join('')}</dl>`;
}
function renderAutomations() {
  if (!state.rules.length) {
    $('#automation-list').innerHTML = `<div class="empty-card"><div class="empty-copy"><h3>Your next post can do more.</h3><p>Choose a post, add a keyword, and write your reply. We’ll send it when someone asks.</p><button class="button secondary" data-action="new">Set up an automation <span>↗</span></button></div><div class="flow-art" aria-label="How a comment becomes a reply"><div class="sample-bubble"><span class="comment-avatar">S</span><div><small>sample_follower commented</small><p>LINK please!</p></div></div><div class="sample-reply">Here’s the link you asked for.<small>your-link.com ↗</small></div><div class="flow-caption">COMMENT IN. REPLY OUT.</div></div></div>`;
    return;
  }
  $('#automation-list').innerHTML = state.rules.map(rule => `<article class="automation-card"><img class="automation-thumb" data-post-thumbnail src="${esc(imageUrl(rule.image_url))}" alt="Post thumbnail"><div class="automation-info"><h3>${esc(brief(rule.caption))}</h3><div>${rule.match_mode === 'any' ? '<span class="keyword-chip">Any comment</span>' : rule.keywords.slice(0,4).map(word => `<span class="keyword-chip">${esc(word.toUpperCase())}</span>`).join('')}${rule.dm_share_enabled ? '<span class="keyword-chip">DM share</span>' : ''}</div><p>${rule.require_follow ? 'Follow required' : 'Comment to DM'}</p>${automationReplyCounts(rule)}</div><div class="automation-actions">${badge(rule.active ? 'active' : 'paused')}${state.mode === 'sandbox' ? `<button class="button secondary" data-action="test" data-id="${esc(rule.id)}">Test comment</button>${rule.dm_share_enabled ? `<button class="button secondary" data-action="test-share" data-id="${esc(rule.id)}">Test DM share</button>` : ''}` : ''}<button class="text-button" data-action="edit" data-id="${esc(rule.id)}">Edit</button><button class="text-button" data-action="duplicate" data-id="${esc(rule.id)}">Duplicate</button><button class="text-button earlier-comments-button" data-action="earlier" data-id="${esc(rule.id)}" ${rule.active ? '' : 'disabled title="Resume this automation to check earlier comments"'}>Reply to earlier comments</button><button class="text-button danger-text" data-action="delete" data-id="${esc(rule.id)}" aria-label="Delete automation">Delete</button><button class="icon-button" data-action="toggle" data-id="${esc(rule.id)}" aria-label="${rule.active ? 'Pause' : 'Resume'} automation" title="${rule.active ? 'Pause' : 'Resume'} automation">${rule.active ? '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6v12M15 6v12"/></svg>' : '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 5 10 7-10 7V5Z"/></svg>'}</button></div></article>`).join('');
}
function renderActivity() {
  const events = state.events.filter(event => activityFilter === 'all' || (activityFilter === 'attention' ? [event.status,event.public_reply?.status].some(status => ['failed','blocked','unknown'].includes(status)) : event.status === activityFilter || event.public_reply?.status === activityFilter));
  $$('.filter-buttons button').forEach(button => button.classList.toggle('selected', button.dataset.filter === activityFilter));
  if (!events.length) {
    $('#activity-list').innerHTML = `<div class="activity-empty"><span>${icon('activity')}</span><h3>${activityFilter === 'attention' ? 'Nothing needs your attention.' : 'No activity yet'}</h3><p>${activityFilter === 'all' ? (state.mode === 'sandbox' ? 'Once a comment comes in, its whole journey appears here.<br>Try a sandbox comment to see your automation in action.' : 'When your audience leaves a comment on a selected post,<br>its processing result will appear here.') : 'Replies with this status will appear here.'}</p></div>`;
    return;
  }
  $('#activity-list').innerHTML = events.map(event => `<article class="activity-card"><div class="activity-top"><span class="comment-avatar">${esc(event.username.slice(0,1).toUpperCase())}</span><span class="activity-name">@${esc(event.username)}</span><span class="activity-date">${esc(relative(event.received_at))} · ${event.source === 'dm_picker' ? 'DM Reel picker (removed)' : event.source === 'dm_unreadable' ? 'Unreadable DM' : event.source === 'dm_share' ? (state.mode === 'sandbox' ? 'Sandbox DM share' : 'DM share') : event.source === 'sandbox' ? 'Sandbox' : event.source === 'reconciliation' ? 'Recovered comment' : event.source === 'older_invite' ? 'Older comment invitation' : event.source === 'earlier_comments' ? 'Earlier comment' : 'Instagram'}</span>${badge(event.status)}</div><p class="activity-comment">“${esc(event.comment)}”</p>${event.automation_deleted ? '<p class="deleted-automation-label">Automation deleted</p>' : ''}<p class="activity-detail">${esc(event.detail)}</p>${event.status === 'accepted' && event.message ? `<div class="reply-text">${esc(event.message)}</div>` : ''}${state.mode === 'sandbox' && event.source === 'older_invite' && event.status === 'waiting' && event.public_reply?.status === 'accepted' ? `<button class="text-button" data-action="simulate-dm" data-id="${esc(event.id)}">Simulate their DM: LINKS ↗</button>` : ''}${event.status === 'failed' && !['older_invite', 'dm_picker'].includes(event.source) ? `<button class="text-button" data-action="retry" data-id="${esc(event.id)}">Retry confirmed failure ↗</button>` : ''}${publicReplySummary(event, true)}${event.status === 'unknown' ? `<button class="text-button" data-action="resolve" data-id="${esc(event.id)}">I checked the conversation. Close without resending.</button>` : ''}</article>`).join('');
}
function renderConnection() {
  const sandbox = state.mode === 'sandbox', account = state.account;
  $('#connection-card').innerHTML = `<div class="big-avatar">${icon('instagram')}</div><h2>${sandbox ? 'A practice space, just for you.' : account ? '@' + esc(account.username) : 'Let’s connect your account.'}</h2>${sandbox ? '<span class="status paused">Sandbox account</span>' : account ? badge(account.status) : '<span class="status paused">Not connected yet</span>'}<p>${sandbox ? 'Explore the workflow with three sample posts. When your Meta app is ready, switch the server to live mode and connect your Instagram account.' : account ? 'Only your selected posts run automations. You can pause a flow or disconnect your account at any time.' : 'Connect through Meta’s official login to choose your posts and send private replies. Your Instagram password stays with Meta.'}</p>${!sandbox ? `<button class="button primary" data-action="connect" ${state.connection.oauth_ready ? '' : 'disabled'}>${account ? 'Reconnect Instagram' : 'Connect Instagram'} ↗</button>` : ''}${account ? '<button class="button secondary" data-action="check">Check connection</button>' : ''}${account && !sandbox ? '<button class="button secondary" data-action="refresh-posts">Refresh posts</button>' : ''}<p class="connection-meta">${sandbox ? 'Sample content only. No real Instagram access.' : account ? 'Last connection check: ' + esc(relative(account.checked_at)) : state.connection.oauth_ready ? 'Meta setup is configured on the server.' : 'Complete the developer setup below to enable connection.'}</p>${account ? `<button class="text-button" data-action="disconnect">${sandbox ? 'Reset sandbox and remove test activity' : 'Disconnect and delete Instagram data'}</button>` : ''}`;
  $('#configuration-list').innerHTML = state.connection.configuration.map(item => `<div class="configuration-row"><code>${esc(item.name)}</code><span>${item.ready ? '✓ Configured' : 'Not configured'}</span></div>`).join('');
  $('#callback-url').textContent = state.connection.callback_url;
  $('#webhook-url').textContent = state.connection.webhook_url;
  $('#load-meta-setup').hidden = sandbox;
  $('#sandbox-setup-note').hidden = !sandbox;
  $('.developer-setup').hidden = !!creatorWorkspace;
  if (creatorWorkspace && !account) {
    $('#connection-card .connection-meta').textContent = state.connection.oauth_ready
      ? 'Accept your Meta tester invitation, then select the business portfolio that contains your professional Instagram account. You need full control of that portfolio. Share only your own Instagram account with this workspace. A Facebook Page is not required.'
      : 'Instagram connection is being prepared by the beta operator. Contact support if you need help.';
  }
}
let builderBaseline = '', pendingBuilderDiscard = null;
function requestBuilderDiscard(action) {
  pendingBuilderDiscard = action;
  $('#unsaved-automation-dialog').showModal();
  $('#keep-automation-editing').focus();
}
$('#keep-automation-editing').addEventListener('click', () => $('#unsaved-automation-dialog').close());
$('#discard-automation-changes').addEventListener('click', () => {
  const action = pendingBuilderDiscard;
  pendingBuilderDiscard = null;
  $('#unsaved-automation-dialog').close();
  if (action) action();
});
$('#unsaved-automation-dialog').addEventListener('close', () => { pendingBuilderDiscard = null; });
function builderSnapshot() {
  return JSON.stringify({selectedPost, duplicateSourceId, posts:[...duplicatePosts], matchMode,
    fields:[...$('#automation-form').querySelectorAll('input,textarea')].map(el => [el.id, el.type === 'checkbox' ? el.checked : el.value])});
}
function builderDirty() { return view === 'builder' && builderBaseline && builderBaseline !== builderSnapshot(); }
function builderCanLeave(next) {
  if (view !== 'builder' || next === 'builder') return true;
  if (savingAutomation) { toast('Wait for the automation to finish saving.'); return false; }
  if (builderDirty()) { requestBuilderDiscard(() => { builderBaseline = builderSnapshot(); navigate(next); }); return false; }
  return true;
}
window.addEventListener('beforeunload', event => {
  if (builderDirty() || savingAutomation) { event.preventDefault(); event.returnValue = ''; }
});
function openBuilder(ruleId = null, duplicate = false) {
  if (!state.account || state.account.status !== 'connected') { navigate('connection'); toast('Connect Instagram before creating your automation.'); return; }
  if (!state.media.length) { navigate('connection'); toast('Refresh your posts after connecting Instagram.'); return; }
  const rule = state.rules.find(item => item.id === ruleId);
  if (duplicate && !rule) { toast('This automation is no longer available.', true); return; }
  duplicateSourceId = duplicate ? rule.id : '';
  duplicatePosts = new Set();
  selectedPost = duplicate ? '' : rule?.media_id || state.media.find(post => !state.rules.some(item => item.media_id === post.id))?.id || state.media[0].id;
  populateEditor(rule || state.rules.find(item => item.media_id === selectedPost));
  navigate('builder');
}
function populateEditor(rule) {
  matchMode = rule?.match_mode || 'keywords';
  $('#keywords').value = rule ? rule.keywords.join(', ') : 'LINK';
  $('#message').value = rule?.message || 'Hey! So happy you liked it. Here’s the link you asked for ♡';
  $('#link').value = rule?.link || '';
  $('#require-follow').checked = !!rule?.require_follow;
  $('#dm-share-enabled').checked = !!rule?.dm_share_enabled;
  $('#public-reply-enabled').checked = !!rule?.public_reply_enabled;
  publicPreviewIndex = 0;
  renderPublicOptions(rule?.public_reply_options?.length ? rule.public_reply_options : ['', '']);
  populateFollowCopy(rule?.follow_copy);
  $('#builder-title').textContent = duplicateSourceId ? 'Duplicate automation' : rule ? 'Edit automation' : 'New automation';
  $('#duplicate-notice').hidden = !duplicateSourceId;
  $('#duplicate-selection').hidden = !duplicateSourceId;
  $('#post-picker-title').textContent = duplicateSourceId ? 'Choose your posts' : 'Choose your post';
  $('#post-picker-description').textContent = duplicateSourceId ? 'Select one or more posts or Reels. Click again to remove a selection.' : 'Only this post or Reel will trigger a reply.';
  $('#duplicate-source-caption').textContent = duplicateSourceId ? rule.caption : '';
  $('#activate-button').innerHTML = (duplicateSourceId ? 'Activate copy' : rule ? 'Save & activate' : 'Activate automation') + ' <span>↗</span>';
  $('#editor-error').textContent = '';
  renderPostOptions(); updateMatch(); updatePreview();
  builderBaseline = builderSnapshot();
}
function populateFollowCopy(copy = state.follow_editor.defaults) {
  $$('[data-follow-copy]').forEach(input => {
    const key = input.dataset.followCopy;
    input.value = copy[key] ?? state.follow_editor.defaults[key];
    input.maxLength = state.follow_editor.limits[key];
  });
}
function readFollowCopy() {
  return Object.fromEntries($$('[data-follow-copy]').map(input => [input.dataset.followCopy, input.value.trim()]));
}
function readPublicOptions() {
  return $$('[data-public-option]').map(input => input.value.trim());
}
function renderPublicOptions(options) {
  $('#public-reply-options').innerHTML = options.map((text, index) => `<div class="public-option"><div class="public-option-heading"><label for="public-option-${index}">Reply option ${index + 1}</label><button type="button" class="text-button" data-remove-public="${index}" aria-label="Remove reply option ${index + 1}" ${options.length <= 2 ? 'disabled' : ''}>Remove</button></div><textarea id="public-option-${index}" data-public-option rows="2" maxlength="${state.public_reply_editor.max_length}" aria-describedby="public-option-${index}-count" placeholder="${index ? 'Just sent you a message ✨' : 'Check your DMs 💌'}">${esc(text)}</textarea><div class="message-meta"><span id="public-option-${index}-count"></span></div></div>`).join('');
}
function updatePublicPreview() {
  const enabled = $('#public-reply-enabled').checked, options = readPublicOptions();
  $('#public-reply-editor').hidden = !enabled;
  $('#public-reply-preview').hidden = !enabled;
  $('#add-public-option').disabled = options.length >= state.public_reply_editor.max_options;
  let invalid = false;
  $$('[data-public-option]').forEach((input,index) => {
    input.required = enabled; input.disabled = !enabled;
    const length = input.value.trim().length, limit = state.public_reply_editor.max_length;
    const emptyOrLong = !length || length > limit;
    invalid ||= emptyOrLong;
    input.setCustomValidity(enabled && emptyOrLong ? `Write a reply within ${limit} characters.` : '');
    const counter = $(`#public-option-${index}-count`);
    counter.textContent = `${length} / ${limit} characters`;
    counter.classList.toggle('over-limit', length > limit);
  });
  const duplicate = new Set(options.map(text => text.toLowerCase())).size !== options.length && options.every(Boolean);
  $('#public-reply-error').textContent = enabled && duplicate ? 'Make each reply option different.' : '';
  const index = publicPreviewIndex % options.length;
  $('#public-preview-label').textContent = `Possible public reply ${index + 1} of ${options.length}`;
  $('#public-preview-account').textContent = '@' + (state.account?.username || 'yourstudio');
  $('#public-preview-text').textContent = options[index] || 'Your public reply will appear here…';
  return enabled && (invalid || duplicate || options.length < 2);
}
function publicReplySummary(event, controls = false) {
  const reply = event.public_reply;
  if (!reply) return '';
  const label = reply.status === 'waiting' ? 'Waiting for DM' : reply.status === 'not_sent' ? 'Not posted' : statusLabel(reply.status);
  return `<div class="public-reply-result"><strong>Public comment reply · ${esc(label)}</strong><p>${esc(reply.text)}</p><small>${esc(reply.detail)}</small>${controls && !event.automation_deleted && ['failed','blocked'].includes(reply.status) ? `<button class="text-button" data-action="public-retry" data-id="${esc(event.id)}">Retry public reply</button>` : ''}${controls && reply.status === 'unknown' ? `<button class="text-button" data-action="public-resolve" data-id="${esc(event.id)}">I checked the post. Close without reposting.</button>` : ''}</div>`;
}
function renderPostOptions() {
  const occupied = new Set(duplicateSourceId ? state.rules.map(rule => rule.media_id) : []);
  if (duplicateSourceId) {
    duplicatePosts = new Set([...duplicatePosts].filter(id => !occupied.has(id) && state.media.some(post => post.id === id)));
    if (!duplicatePosts.has(selectedPost)) selectedPost = [...duplicatePosts][0] || '';
  }
  const isSelected = post => duplicateSourceId ? duplicatePosts.has(post.id) : post.id === selectedPost;
  const options = state.media.map(post => `<button class="post-option ${isSelected(post) ? 'selected' : ''}" type="button" data-post="${esc(post.id)}" aria-label="${occupied.has(post.id) ? 'Already has an automation: ' : 'Select '}${esc(brief(post.caption))}" aria-pressed="${isSelected(post)}" ${occupied.has(post.id) ? 'disabled title="Already has an automation"' : savingAutomation ? 'disabled' : ''}><img data-post-thumbnail src="${esc(imageUrl(post.image_url))}" alt=""><span class="post-type">${occupied.has(post.id) ? 'IN USE' : post.kind === 'VIDEO' ? 'REEL' : post.kind === 'CAROUSEL_ALBUM' ? 'CAROUSEL' : 'POST'}</span></button>`).join('');
  // Preserve keyboard focus when background polling finds no picker changes.
  if (postOptionsMarkup !== options) { $('#post-options').innerHTML = options; postOptionsMarkup = options; }
  $('#selected-post-caption').textContent = duplicateSourceId ? duplicatePosts.size ? 'The copied settings apply to every selected post. Each copy can be edited separately later.' : state.media.some(post => !occupied.has(post.id)) ? 'Choose posts or Reels for your copies, up to 100 at a time.' : 'All loaded posts already have automations. Refresh posts after publishing another Reel.' : state.media.find(post => post.id === selectedPost)?.caption || '';
  $('#duplicate-count').textContent = `${duplicatePosts.size} ${duplicatePosts.size === 1 ? 'post selected' : 'posts selected'}`;
  $('#clear-duplicate-selection').disabled = savingAutomation || !duplicatePosts.size;
  $('#duplicate-post-list').innerHTML = state.media.filter(post => duplicatePosts.has(post.id)).map(post => `<li>${esc(brief(post.caption,110))}</li>`).join('');
}
function updateMatch() {
  $$('[data-match]').forEach(button => { button.classList.toggle('selected', button.dataset.match === matchMode); button.setAttribute('aria-pressed',button.dataset.match === matchMode); });
  $('#keyword-field').hidden = matchMode === 'any'; $('#any-comment-note').hidden = matchMode !== 'any';
  updatePreview();
}
function updatePreview() {
  const message = $('#message').value.trim(), link = $('#link').value.trim();
  const bytes = new TextEncoder().encode(message + (link ? '\n\n' + link : '')).length;
  $('#message-count').textContent = `${bytes.toLocaleString()} / 1,000 bytes`;
  $('#message-count').classList.toggle('over-limit', bytes > 1000);
  const gated = $('#require-follow').checked;
  $('#activation-note').textContent = $('#dm-share-enabled').checked ? 'New comments and DM shares after activation.' : 'Only new comments after activation.';
  let invalidCopy = false;
  $$('[data-follow-copy]').forEach(input => {
    input.disabled = !gated;
    input.required = gated;
    const length = input.value.trim().length, limit = state.follow_editor.limits[input.dataset.followCopy];
    const invalid = !length || length > limit;
    invalidCopy ||= invalid;
    input.setCustomValidity(gated && invalid ? `Enter between 1 and ${limit} characters.` : '');
    const counter = $('#' + input.id + '-count');
    counter.textContent = `${length} / ${limit} characters`;
    counter.classList.toggle('over-limit', length > limit);
  });
  const invalidPublic = updatePublicPreview();
  $('#activate-button').disabled = savingAutomation || !selectedPost || bytes > 1000 || (gated && invalidCopy) || invalidPublic;
  if (duplicateSourceId) $('#activate-button').innerHTML = (duplicatePosts.size > 1 ? `Activate ${duplicatePosts.size} copies` : 'Activate copy') + ' <span>↗</span>';
  $('#follow-explainer').hidden = !gated;
  $('#follow-preview').hidden = !gated;
  const copy = readFollowCopy();
  $('#follow-preview').innerHTML = `<div class="dm-preview">${esc(copy.opening_text)}<span class="preview-button">${esc(copy.opening_button)}</span></div><div class="preview-check">We check their follow status</div><div class="dm-preview">${esc(copy.follow_text)}<span class="preview-button">${esc(copy.profile_button)}</span><span class="preview-button">${esc(copy.check_button)}</span></div><div class="preview-check">Follow confirmed</div>`;
  $('#follow-profile-destination').textContent = `Opens @${state.account?.username || 'yourstudio'} on Instagram.`;
  $('#preview-caption').textContent = gated ? 'Your details, only after a verified follow.' : 'Your message, automatically.';
  $('#preview-comment').textContent = matchMode === 'any' ? 'Love this! ♡' : ($('#keywords').value.split(',')[0].trim() || 'LINK') + ' ♡';
  $('#preview-message').textContent = message || 'Your message will appear here…';
  if (link) { const node = document.createElement('span'); node.className = 'preview-link'; node.textContent = '\n\n' + link; $('#preview-message').append(node); }
  $('#preview-image').src = imageUrl(state?.media.find(post => post.id === selectedPost)?.image_url);
  $('#preview-account').textContent = state?.account?.username || 'yourstudio';
}
function openTest(rule, trigger = 'comment') {
  if (!rule.active) { toast('Resume this automation before testing it.'); return; }
  testMediaId = rule.media_id; testEventId = ''; testTrigger = trigger;
  const share = trigger === 'share';
  $('#test-title').textContent = share ? 'Share this post in a sample DM.' : 'Leave a sample comment.';
  $('#test-comment-field').hidden = share;
  $('#test-comment').disabled = share;
  $('#run-test').textContent = share ? 'Test DM share ↗' : 'Test comment ↗';
  $('#test-comment').value = rule.match_mode === 'any' ? 'Love this!' : rule.keywords[0].toUpperCase() + ' please!';
  $('#test-result').hidden = true;
  $('#follow-test-controls').hidden = true;
  $('#test-dialog').showModal();
}
function updateTestResult() {
  if (!testEventId) return;
  const event = state.events.find(item => item.id === testEventId);
  if (!event) return;
  const node = $('#test-result'); node.hidden = false;
  $('#follow-test-controls').hidden = !(event.require_follow && event.status === 'waiting');
  node.classList.toggle('neutral', event.status !== 'accepted');
  node.innerHTML = `<strong>${esc(statusLabel(event.status))}</strong>${esc(event.detail)}${event.status === 'accepted' ? `<span class="test-message">${esc(event.message)}</span>` : ''}${publicReplySummary(event)}`;
}
async function perform(action, id) {
  const rule = state.rules.find(item => item.id === id);
  switch(action) {
    case 'test-not-following':
    case 'test-following': await api('/api/simulate/follow', {method:'POST',body:JSON.stringify({event_id:testEventId,following:action === 'test-following'})}); await refresh(); setTimeout(() => refresh().catch(() => {}),700); break;
    case 'new': openBuilder(); break;
    case 'edit': openBuilder(id); break;
    case 'duplicate': openBuilder(id, true); break;
    case 'earlier': await openEarlier(rule); break;
    case 'delete':
      if (!rule) { toast('This automation is no longer available.'); await refresh(); break; }
      deleteRuleId = rule.id;
      $('#delete-post-caption').textContent = rule.caption;
      $('#delete-automation-error').textContent = '';
      $('#delete-automation-dialog').showModal();
      $('#cancel-delete-automation').focus();
      break;
    case 'test': openTest(rule); break;
    case 'test-share': openTest(rule, 'share'); break;
    case 'toggle': await api('/api/rules/' + id, {method:'PATCH',body:JSON.stringify({active:!rule.active})}); await refresh(); toast(rule.active ? 'Automation paused. Pending replies were cancelled.' : 'Automation resumed for new triggers.'); break;
    case 'connect': { const result = await api('/api/connection/start',{method:'POST',body:'{}'}); window.location.assign(result.url); break; }
    case 'check': await api('/api/connection/check',{method:'POST',body:'{}'}); await refresh(); toast(state.account?.status === 'connected' ? 'Connection check complete.' : 'Your connection needs attention.'); break;
    case 'refresh-posts': await refreshPosts(); toast('Your posts are refreshed.'); break;
    case 'disconnect': {
      if (!window.confirm(state.mode === 'sandbox' ? 'Reset all sandbox automations and test activity? Invoice records will be kept.' : 'Disconnect Instagram and delete its automations, saved credentials, and activity? Invoices and creator billing details will be kept.')) return;
      const result = await api('/api/connection/disconnect',{method:'POST',body:JSON.stringify({confirm:'disconnect'})}); await refresh(); toast(result.warning || (state.mode === 'sandbox' ? 'Sandbox reset. A fresh start.' : 'Instagram disconnected. Invoice records are kept.')); break;
    }
    case 'simulate-dm': await api('/api/simulate/dm',{method:'POST',body:JSON.stringify({event_id:id})}); await refresh(); setTimeout(() => refresh().catch(() => {}),700); break;
    case 'retry': await api('/api/events/' + id + '/retry',{method:'POST',body:'{}'}); await refresh(); toast('Reply queued for another attempt.'); break;
    case 'resolve': if (!window.confirm('Confirm you checked the Instagram conversation. This closes the item without sending another message.')) return; await api('/api/events/' + id + '/resolve',{method:'POST',body:'{}'}); await refresh(); toast('Marked as reviewed. No message was sent.'); break;
    case 'public-retry': await api('/api/events/' + id + '/public-reply/retry',{method:'POST',body:'{}'}); await refresh(); toast('Public reply queued with the same wording.'); break;
    case 'public-resolve': if (!window.confirm('Confirm you checked the Instagram post. This closes the public reply without posting again.')) return; await api('/api/events/' + id + '/public-reply/resolve',{method:'POST',body:'{}'}); await refresh(); toast('Public reply closed without reposting.'); break;
  }
}
document.addEventListener('click', async event => {
  const nav = event.target.closest('[data-view]'); if (nav) navigate(nav.dataset.view);
  const action = event.target.closest('[data-action]');
  if (action) { action.disabled = true; try { await perform(action.dataset.action,action.dataset.id); } catch(error) { toast(error.message,true); } finally { action.disabled = false; } }
  const post = event.target.closest('[data-post]');
  if (post && !post.disabled) {
    if (duplicateSourceId) {
      if (duplicatePosts.has(post.dataset.post)) duplicatePosts.delete(post.dataset.post);
      else {
        if (duplicatePosts.size >= 100) { toast('Choose up to 100 posts at a time.', true); return; }
        duplicatePosts.add(post.dataset.post);
      }
      selectedPost = duplicatePosts.has(post.dataset.post) ? post.dataset.post : [...duplicatePosts][0] || '';
      renderPostOptions(); updatePreview();
    } else if (post.dataset.post !== selectedPost) {
      const selectPost = () => { selectedPost = post.dataset.post; populateEditor(state.rules.find(item => item.media_id === selectedPost)); };
      if (builderDirty()) { requestBuilderDiscard(selectPost); return; }
      selectPost();
    }
  }
  const match = event.target.closest('[data-match]'); if (match) { matchMode = match.dataset.match; updateMatch(); }
  const remove = event.target.closest('[data-remove-public]');
  if (remove) { const options = readPublicOptions(); if (options.length > 2) { options.splice(Number(remove.dataset.removePublic), 1); renderPublicOptions(options); updatePreview(); } }
  const filter = event.target.closest('[data-filter]'); if (filter) { activityFilter = filter.dataset.filter; renderActivity(); }
});
$('#new-automation').addEventListener('click', () => openBuilder());
$('#cancel-delete-automation').addEventListener('click', () => $('#delete-automation-dialog').close());
$('#delete-automation-dialog').addEventListener('cancel', event => { if (deletingAutomation) event.preventDefault(); });
$('#delete-automation-dialog').addEventListener('close', () => { deleteRuleId = ''; });
$('#delete-automation-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (deletingAutomation || !deleteRuleId) return;
  deletingAutomation = true;
  $('#confirm-delete-automation').disabled = true;
  $('#cancel-delete-automation').disabled = true;
  $('#delete-automation-error').textContent = '';
  try {
    await api('/api/rules/' + deleteRuleId, {method:'DELETE',body:JSON.stringify({confirm:'delete'})});
    $('#delete-automation-dialog').close();
    if ($('#test-dialog').open) $('#test-dialog').close();
    testEventId = '';
    navigate('automations');
    toast('Automation deleted. Pending replies were cancelled. Activity history is saved.');
    await refresh();
  } catch(error) {
    if ($('#delete-automation-dialog').open) $('#delete-automation-error').textContent = error.message;
    else toast('Automation deleted. Refresh the page to update the list.', true);
  } finally {
    deletingAutomation = false;
    $('#confirm-delete-automation').disabled = false;
    $('#cancel-delete-automation').disabled = false;
  }
});
$('#back-to-automations').addEventListener('click', () => navigate('automations'));
$('#clear-duplicate-selection').addEventListener('click', () => {
  duplicatePosts.clear(); selectedPost = ''; renderPostOptions(); updatePreview();
});
$('#close-test').addEventListener('click', () => $('#test-dialog').close());
$('#refresh-activity').addEventListener('click', () => refresh().then(() => toast('Activity is up to date.')).catch(error => toast(error.message,true)));
$('#refresh-posts').addEventListener('click', async () => {
  try { await refreshPosts(); toast('Posts refreshed.'); } catch(error) { toast(error.message,true); }
});
['#message','#link','#keywords','#require-follow','#dm-share-enabled'].forEach(id => $(id).addEventListener('input',updatePreview));
$('#public-reply-enabled').addEventListener('input', updatePreview);
$('#public-reply-options').addEventListener('input', updatePreview);
$('#add-public-option').addEventListener('click', () => { const options = readPublicOptions(); if (options.length < state.public_reply_editor.max_options) { renderPublicOptions([...options, '']); updatePreview(); $(`[id="public-option-${options.length}"]`).focus(); } });
$('#next-public-preview').addEventListener('click', () => { publicPreviewIndex++; updatePreview(); });
$$('[data-follow-copy]').forEach(input => input.addEventListener('input', updatePreview));
$('#reset-follow-copy').addEventListener('click', () => { populateFollowCopy(); updatePreview(); });
$('#automation-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (savingAutomation || !selectedPost) return;
  savingAutomation = true; $('#activate-button').disabled = true; $('#editor-error').textContent = '';
  renderPostOptions();
  try {
    const path = duplicateSourceId ? '/api/rules/' + encodeURIComponent(duplicateSourceId) + '/duplicate' : '/api/rules';
    const result = await api(path,{method:'POST',body:JSON.stringify({...(duplicateSourceId ? {media_ids:[...duplicatePosts]} : {media_id:selectedPost}),match_mode:matchMode,keywords:$('#keywords').value.split(',').map(value => value.trim()).filter(Boolean),message:$('#message').value,link:$('#link').value,require_follow:$('#require-follow').checked,dm_share_enabled:$('#dm-share-enabled').checked,public_reply_enabled:$('#public-reply-enabled').checked,...($('#public-reply-enabled').checked ? {public_reply_options:readPublicOptions()} : {}),...($('#require-follow').checked ? {follow_copy:readFollowCopy()} : {})})});
    duplicateSourceId = '';
    duplicatePosts.clear();
    builderBaseline = ''; savingAutomation = false;
    await refresh(); navigate('automations'); toast(result.count ? `${result.count === 1 ? '1 copy is' : result.count + ' copies are'} active for new triggers on the selected posts.` : state.mode === 'sandbox' ? 'Automation ready. Try a sample trigger.' : 'Automation active for new triggers on this post.');
  } catch(error) { $('#editor-error').textContent = error.message; } finally { savingAutomation = false; renderPostOptions(); updatePreview(); }
});
$('#test-form').addEventListener('submit', async event => {
  event.preventDefault(); $('#run-test').disabled = true;
  try {
    const result = await api(testTrigger === 'share' ? '/api/simulate/share' : '/api/simulate',{method:'POST',body:JSON.stringify({media_id:testMediaId,comment:$('#test-comment').value,username:$('#test-username').value})});
    testEventId = result.id; await refresh();
    setTimeout(() => refresh().catch(() => {}),700);
  } catch(error) { toast(error.message,true); } finally { $('#run-test').disabled = false; }
});
$('#login-form').addEventListener('submit',async event => {
  event.preventDefault(); $('#login-error').textContent = '';
  try { const result = await api('/api/login',{method:'POST',body:JSON.stringify({password:$('#password').value})}); csrfToken = result.csrf; $('#password').value = ''; $('#login-view').hidden = true; $('#workspace').hidden = false; $('#logout-button').hidden = false; $('#beta-admin-link').hidden = false; await refresh(); navigate(location.hash.slice(1) || 'home'); await window.justCreatePwa?.start(); }
  catch(error) { $('#login-error').textContent = error.message; }
});

async function loadMetaSetup() {
  const setup = await api('/api/setup');
  $('#meta-setup-panel').hidden = false;
  $('#meta-app-id').value = setup.app_id;
  $('#meta-config-id').value = setup.config_id;
  $('#meta-app-secret').value = '';
  $('#meta-app-secret').required = !setup.app_secret_saved;
  $('#meta-secret-hint').textContent = setup.app_secret_saved ? 'A secret is saved. Leave this blank to keep it when using the same app ID.' : 'Find this under App settings, Basic, in Meta. Use the Meta app secret, not a separate Instagram app secret.';
  $('#setup-verify-token').textContent = setup.verify_token || 'Save your app details first to generate this value.';
  $('#setup-privacy-url').textContent = setup.privacy_url;
  $('#setup-deletion-url').textContent = setup.deletion_url;
  $('#meta-setup-form').querySelectorAll('input,button').forEach(input => { input.disabled = setup.locked; });
  if (setup.locked) $('#meta-setup-result').textContent = 'Setup is locked while your Instagram account is connected.';
}
$('#load-meta-setup').addEventListener('click', async () => {
  try { await loadMetaSetup(); } catch (error) { toast(error.message, true); }
});
$('#meta-setup-form').addEventListener('submit', async event => {
  event.preventDefault();
  $('#save-meta-setup').disabled = true;
  $('#meta-setup-result').textContent = '';
  const payload = {app_id:$('#meta-app-id').value.trim(), config_id:$('#meta-config-id').value.trim(), app_secret:$('#meta-app-secret').value.trim(), workspace_password:$('#setup-workspace-password').value};
  try {
    await api('/api/setup', {method:'POST', body:JSON.stringify(payload)});
    $('#meta-setup-result').textContent = 'Saved. Configure the webhook in Meta, then connect Instagram above. Saving these details does not verify your Meta permissions.';
    await refresh();
    await loadMetaSetup();
  } catch (error) { $('#meta-setup-result').textContent = error.message; }
  finally { $('#meta-app-secret').value = ''; $('#setup-workspace-password').value = ''; $('#save-meta-setup').disabled = false; }
});
$('#logout-button').addEventListener('click',async () => { try { await window.justCreatePwa?.beforeLogout(); const result = await api('/api/logout',{method:'POST',body:'{}'}); if (result.redirect === '/beta') window.location.assign('/beta'); else window.location.reload(); } catch(error) { toast(error.message,true); } });
window.addEventListener('hashchange', () => { if (navigate(location.hash.slice(1)) === false) history.replaceState(null, '', '#' + (view === 'builder' ? 'automations' : view)); });
async function boot() {
  hydrateIcons();
  try {
    const auth = await api('/api/session'); csrfToken = auth.csrf;
    creatorWorkspace = auth.workspace || null;
    $('#creator-workspace-identity').textContent = creatorWorkspace ? creatorWorkspace.email : '';
    $('#beta-admin-link').hidden = !!creatorWorkspace || !auth.authenticated;
    $('#loading').hidden = true;
    if (!auth.authenticated) { $('#login-view').hidden = false; return; }
    $('#workspace').hidden = false; $('#logout-button').hidden = !auth.password_required;
    const outcome = new URLSearchParams(location.search).get('connection');
    await refresh(); navigate(outcome ? 'connection' : location.hash.slice(1) || 'home');
    await window.justCreatePwa?.start();
    if (outcome === 'success') toast('Instagram is connected. Your posts are ready.');
    else if (outcome) toast(outcome === 'cancelled' ? 'Connection was cancelled. You can try again.' : state.health.connection_error || 'Connection was not completed. Try again from this workspace.',true);
  } catch(error) { $('#loading').textContent = 'Could not open the workspace. Refresh to try again.'; $('#loading').hidden = false; toast(error.message,true); }
}
setInterval(() => { if (!document.hidden && !$('#workspace').hidden) refresh().catch(() => { $('#worker-status').textContent = '○ Connection interrupted. Retrying…'; }); }, 4000);
boot();
