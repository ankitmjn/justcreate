let earlierPreview = null, earlierBusy = false, earlierDirty = false, earlierRun = 0;
const earlierReasons = {already_handled:'Already handled or queued', repeated_person:'Extra comments from the same person', outside_window:'Older than seven days', no_match:'No keyword match', own_comment:'Your own comments', unavailable:'Missing comment details', newer_comment:'Arrived after the preview started'};

function earlierFilterValue() {
  return $('#earlier-filter-mode').value === 'saved' ? null : $('#earlier-keywords').value.split(/[,\n]+/).map(word => word.trim()).filter(Boolean);
}

function updateEarlierControls() {
  const ready = earlierPreview?.complete, count = earlierPreview?.counts.eligible || 0;
  $('#earlier-filter-controls').disabled = earlierBusy || !ready;
  $('#earlier-invite-fields').hidden = $('#earlier-action').value !== 'invite';
  $('#earlier-keyword-fields').hidden = $('#earlier-filter-mode').value !== 'keywords';
  $('#earlier-update').disabled = earlierBusy || !ready || !earlierDirty;
  $('#earlier-cancel').disabled = earlierBusy;
  $('#earlier-close').disabled = earlierBusy;
  $('#earlier-send').disabled = earlierBusy || earlierDirty || !ready || !count;
  $('#earlier-send').textContent = earlierDirty ? 'Update preview first' : !ready ? 'Checking comments…' : earlierPreview?.action === 'invite' ? `${state.mode === 'sandbox' ? 'Simulate' : 'Post'} ${count} ${count === 1 ? 'invitation' : 'invitations'}` : state.mode === 'sandbox' ? `Simulate ${count} ${count === 1 ? 'reply' : 'replies'}` : `Send to ${count} ${count === 1 ? 'person' : 'people'}`;
  $('#earlier-filter-status').textContent = earlierDirty ? 'The list below shows the previous filter. Update the preview before sending.' : '';
}

function changeEarlierFilter() {
  earlierDirty = !!earlierPreview && (JSON.stringify(earlierFilterValue()) !== JSON.stringify(earlierPreview.filter.keywords) || $('#earlier-action').value !== earlierPreview.action || ($('#earlier-action').value === 'invite' && $('#earlier-invite-text').value !== earlierPreview.invite_text));
  updateEarlierControls();
}

function renderEarlier(preview) {
  earlierPreview = preview;
  const count = preview.counts.eligible, settings = preview.settings;
  $('#earlier-progress').textContent = preview.complete ? `${preview.scanned} comments checked. ${count} ${count === 1 ? 'person qualifies' : 'people qualify'}.` : `Checking comments… ${preview.scanned} checked so far.`;
  if (preview.complete && preview.recovered) $('#earlier-progress').textContent += ` Recovered ${preview.recovered} from saved notifications and verified them with Instagram.`;
  if (preview.complete && !preview.scanned) $('#earlier-progress').textContent = 'Instagram returned no readable comments for this preview. Comments visible in Instagram may still be missing here.';
  $('#earlier-results').hidden = false;
  $('#earlier-eligible-count').textContent = count;
  $('#earlier-scanned-count').textContent = preview.scanned;
  $('#earlier-skipped-count').textContent = preview.scanned - count;
  $('#earlier-limited').hidden = !preview.limited;
  $('#earlier-filter').textContent = settings.match_mode === 'any' ? 'Matches any comment.' : 'Matches: ' + settings.keywords.map(word => word.toUpperCase()).join(', ');
  $('#earlier-reasons').innerHTML = Object.entries(earlierReasons).filter(([key]) => preview.counts[key]).map(([key,label]) => `<li>${esc(key === 'outside_window' && preview.action === 'invite' ? 'Within the last seven days' : label)}: ${preview.counts[key]}</li>`).join('');
  $('#earlier-people').innerHTML = preview.people.map(person => `<li><strong>@${esc(person.username)}</strong><span>${esc(person.text || '(No comment text)')}</span><small>${esc(new Date(person.created_at * 1000).toLocaleString())}</small></li>`).join('');
  $('#earlier-empty').hidden = count > 0;
  const copy = settings.follow_copy;
  $('#earlier-messages').innerHTML = `${settings.require_follow ? `<strong>Opening DM</strong><p>${esc(copy.opening_text)}</p><small>Button: ${esc(copy.opening_button)}</small><strong>Follow reminder</strong><p>${esc(copy.follow_text)}</p><small>Buttons: ${esc(copy.profile_button)}, ${esc(copy.check_button)}</small>` : ''}<strong>${settings.require_follow ? 'Details after a verified follow' : 'Direct message'}</strong><p>${esc(settings.message)}</p><strong>Public comment reply</strong>${settings.public_reply_enabled ? `<p>One of these options will be chosen for each person, after the opening DM is accepted.</p><ol>${settings.public_reply_options.map(option => `<li>${esc(option)}</li>`).join('')}</ol>` : '<p>Off for this automation.</p>'}`;
  if (preview.action === 'invite') {
    $('#earlier-messages').innerHTML = `<strong>Public invitation</strong><p>${esc(preview.invite_text)}</p><strong>Details after they DM LINKS</strong><p>${esc(settings.message)}</p><small>No follow check. We reply only after an invited person sends a fresh DM.</small>`;
  }
  if (!earlierDirty) {
    $('#earlier-action').value = preview.action;
    $('#earlier-invite-text').value = preview.invite_text;
    $('#earlier-filter-mode').value = preview.filter.keywords === null ? 'saved' : 'keywords';
    if (preview.filter.keywords !== null) $('#earlier-keywords').value = preview.filter.keywords.join(', ');
  }
  updateEarlierControls();
}

async function openEarlier(rule) {
  if (!rule?.active) { toast('Save and activate this automation before checking earlier comments.'); return; }
  const run = ++earlierRun;
  earlierPreview = null;
  earlierBusy = false;
  earlierDirty = false;
  $('#earlier-action').value = 'private_reply';
  $('#earlier-invite-text').value = '';
  $('#earlier-filter-mode').value = 'saved';
  $('#earlier-keywords').value = (rule.keywords?.length ? rule.keywords : ['LINK','LINKS']).join(', ');
  updateEarlierControls();
  $('#earlier-caption').textContent = rule.caption;
  $('#earlier-error').textContent = '';
  $('#earlier-results').hidden = true;
  $('#earlier-send').disabled = true;
  $('#earlier-send').textContent = 'Checking comments…';
  $('#earlier-progress').textContent = state.mode === 'sandbox' ? 'Loading sample comments. Nothing will be sent to Instagram.' : 'Reading earlier comments from Instagram. Nothing is sent during this check.';
  $('#earlier-dialog').showModal();
  $('#earlier-cancel').focus();
  try {
    let preview = await api('/api/rules/' + rule.id + '/earlier-comments', {method:'POST',body:'{}'});
    while (run === earlierRun && $('#earlier-dialog').open) {
      renderEarlier(preview);
      if (preview.complete) break;
      preview = await api('/api/earlier-comments/' + preview.id + '/scan', {method:'POST',body:'{}'});
    }
  } catch(error) {
    if (run === earlierRun && $('#earlier-dialog').open) {
      $('#earlier-error').textContent = error.message;
      $('#earlier-progress').textContent = 'The preview could not finish. Close it and try again.';
      $('#earlier-send').disabled = true;
    }
  }
}

function closeEarlier() { if (!earlierBusy) $('#earlier-dialog').close(); }
async function updateEarlierFilter() {
  if (earlierBusy || !earlierPreview?.complete || !earlierDirty) return;
  earlierBusy = true;
  $('#earlier-error').textContent = '';
  $('#earlier-update').textContent = 'Updating…';
  updateEarlierControls();
  try {
    const preview = await api('/api/earlier-comments/' + earlierPreview.id + '/filter', {method:'POST',body:JSON.stringify({keywords:earlierFilterValue(),revision:earlierPreview.filter.revision,action:$('#earlier-action').value,invite_text:$('#earlier-invite-text').value})});
    earlierDirty = false;
    renderEarlier(preview);
  } catch(error) { $('#earlier-error').textContent = error.message; }
  finally {
    earlierBusy = false;
    $('#earlier-update').textContent = 'Update preview';
    updateEarlierControls();
  }
}
$('#earlier-action').addEventListener('change', () => {
  if ($('#earlier-action').value === 'invite' && $('#earlier-filter-mode').value === 'saved') {
    $('#earlier-filter-mode').value = 'keywords';
    $('#earlier-keywords').value = 'LINK, LINKS';
  }
  changeEarlierFilter();
});
$('#earlier-invite-text').addEventListener('input', changeEarlierFilter);
$('#earlier-filter-mode').addEventListener('change', changeEarlierFilter);
$('#earlier-keywords').addEventListener('input', changeEarlierFilter);
$('#earlier-keywords').addEventListener('keydown', event => {
  if (event.key === 'Enter') { event.preventDefault(); updateEarlierFilter(); }
});
$('#earlier-update').addEventListener('click', updateEarlierFilter);
$('#earlier-link-preset').addEventListener('click', () => {
  $('#earlier-filter-mode').value = 'keywords';
  $('#earlier-keywords').value = 'LINK, LINKS';
  changeEarlierFilter();
  updateEarlierFilter();
});
$('#earlier-cancel').addEventListener('click', closeEarlier);
$('#earlier-close').addEventListener('click', closeEarlier);
$('#earlier-dialog').addEventListener('close', () => { earlierRun++; earlierPreview = null; });
$('#earlier-dialog').addEventListener('cancel', event => { if (earlierBusy) event.preventDefault(); });
$('#earlier-send').addEventListener('click', async () => {
  if (earlierBusy || earlierDirty || !earlierPreview?.complete || !earlierPreview.counts.eligible) return;
  earlierBusy = true;
  $('#earlier-error').textContent = '';
  updateEarlierControls();
  try {
    const result = await api('/api/earlier-comments/' + earlierPreview.id + '/send', {method:'POST',body:JSON.stringify({confirm:'send',filter_revision:earlierPreview.filter.revision})});
    $('#earlier-dialog').close();
    navigate('activity');
    toast(result.action === 'invite' ? `${result.queued} ${result.queued === 1 ? 'invitation' : 'invitations'} queued. Details will be sent after they DM LINKS.` : result.queued ? `${result.queued} earlier ${result.queued === 1 ? 'reply queued' : 'replies queued'}. Follow progress in Activity.` : 'No replies were queued. These comments were already handled or are no longer eligible.');
    try { await refresh(); } catch { toast('Replies were queued. Refresh the page to see their activity.',true); }
  } catch(error) { $('#earlier-error').textContent = error.message; }
  finally {
    earlierBusy = false;
    updateEarlierControls();
  }
});
