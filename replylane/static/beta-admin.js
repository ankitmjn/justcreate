'use strict';
const node = id => document.getElementById(id);
let adminCsrf = '';
async function adminApi(path, data) {
  const response = await fetch(path, {credentials:'same-origin', method:data ? 'POST' : 'GET', headers:{'Content-Type':'application/json','X-CSRF-Token':adminCsrf}, ...(data ? {body:JSON.stringify(data)} : {})});
  const result = await response.json().catch(() => ({}));
  if (!response.ok) { if (response.status === 401 || response.status === 403) node('operator-signin').hidden = false; throw new Error(result.error || 'Operator access is required.'); }
  return result;
}
function button(label, action) { const item = document.createElement('button'); item.type = 'button'; item.textContent = label; item.addEventListener('click', async () => { item.disabled = true; node('admin-error').textContent = ''; try { await action(); } catch(error) { node('admin-error').textContent = error.message; } finally { item.disabled = false; } }); return item; }
function person(parent, name, detail) { const row = document.createElement('li'); row.className = 'person'; const identity = document.createElement('div'); const title = document.createElement('strong'); title.textContent = name; const small = document.createElement('small'); small.textContent = detail; identity.append(title, small); const actions = document.createElement('div'); actions.className = 'person-actions'; row.append(identity, actions); parent.append(row); return actions; }
function showLink(result, description) { node('created-invitation').hidden = false; node('invite-url').value = result.url; node('link-description').textContent = description; node('copy-invite').textContent = 'Copy link'; }
async function refreshAdmin() {
  const data = await adminApi('/api/beta-admin');
  const open = Boolean(data.signup_url);
  node('shared-panel').hidden = false;
  node('shared-link').hidden = !open;
  node('shared-link').value = data.signup_url || '';
  node('copy-shared').hidden = !open;
  node('copy-shared').textContent = 'Copy signup link';
  node('make-public').hidden = !open || data.public_signup;
  node('replace-shared').hidden = !open;
  node('replace-shared').textContent = data.public_signup ? 'Switch to private link' : 'Replace link';
  node('toggle-shared').textContent = open ? 'Pause signups' : data.public_signup ? 'Reopen public signups' : 'Open signups';
  node('shared-status').textContent = !open ? 'Shared signups are closed.' :
    data.reserved >= data.capacity ? 'The beta is full. Signups will resume when a place opens.' :
    (data.public_signup ? 'Public signup is open. Anyone can join without a code. ' : 'Private signup is open. Send the full link only to your testers. ') +
    (data.capacity - data.reserved) + ' places available.';
  node('beta-capacity').textContent = data.reserved + ' of ' + data.capacity + ' beta places reserved';
  node('invite-submit').disabled = data.reserved >= data.capacity;
  const creators = node('creator-list'); creators.replaceChildren();
  for (const user of data.users) {
    const handle = user.instagram ? ' · @' + user.instagram + ' (provided at signup)' : '';
    const actions = person(creators, user.name, user.email + handle + (user.enabled ? ' · Active' : ' · Suspended'));
    if (user.enabled) {
      actions.append(button('Password reset link', async () => showLink(await adminApi('/api/beta-admin/users/' + user.id + '/reset', {}), 'Send this password reset link to ' + user.email + '. It expires in one hour.')));
      actions.append(button('Suspend access', async () => { if (!confirm('Suspend this creator’s login and stop their background processing? Their data will be retained.')) return; await adminApi('/api/beta-admin/users/' + user.id + '/suspend', {}); await refreshAdmin(); }));
    } else {
      actions.append(button('Restore access', async () => { await adminApi('/api/beta-admin/users/' + user.id + '/resume', {}); await refreshAdmin(); }));
    }
  }
  if (!data.users.length) creators.textContent = 'No creators have joined yet.';
  const invites = node('invitation-list'); invites.replaceChildren();
  for (const invite of data.invitations.filter(item => !item.used_at && !item.revoked_at && item.expires_at > Date.now()/1000)) {
    const actions = person(invites, invite.name, invite.email + (invite.user_id ? ' · Password reset' : ' · Invitation pending'));
    actions.append(button('Revoke link', async () => { await adminApi('/api/beta-admin/invites/' + invite.id + '/revoke', {}); await refreshAdmin(); }));
  }
  if (!invites.children.length) invites.textContent = 'No pending invitations.';
}
async function changeSignupLink(action) {
  const controls = document.querySelectorAll('.signup-actions button');
  for (const control of controls) control.disabled = true;
  node('admin-error').textContent = '';
  try {
    await adminApi('/api/beta-admin/signup-link', {action});
    await refreshAdmin();
  } catch (error) {
    node('admin-error').textContent = error.message;
  } finally {
    for (const control of controls) control.disabled = false;
  }
}
node('toggle-shared').addEventListener('click', () => changeSignupLink(node('shared-link').value ? 'pause' : 'open'));
node('make-public').addEventListener('click', () => {
  if (confirm('Open public signup? Anyone who finds the signup page can take an available place without an invitation code.')) changeSignupLink('public');
});
node('replace-shared').addEventListener('click', () => {
  if (confirm('Create a new private link? This closes public signup and disables previous shared links. Existing accounts and personal invitations will still work.')) changeSignupLink('replace');
});
node('copy-shared').addEventListener('click', async () => {
  const input = node('shared-link');
  try {
    await navigator.clipboard.writeText(input.value);
    node('copy-shared').textContent = 'Copied';
  } catch {
    input.select();
    node('copy-shared').textContent = 'Select and copy the link above';
  }
});
node('invite-form').addEventListener('submit', async event => {
  event.preventDefault(); node('invite-submit').disabled = true; node('admin-error').textContent = '';
  try { const email = node('invite-email').value.trim(); showLink(await adminApi('/api/beta-admin/invites', {email, name:node('invite-name').value.trim()}), 'Send this invitation to ' + email + '. It expires in seven days.'); node('invite-form').reset(); await refreshAdmin(); }
  catch(error) { node('admin-error').textContent = error.message; node('invite-submit').disabled = false; }
});
node('copy-invite').addEventListener('click', async () => { try { await navigator.clipboard.writeText(node('invite-url').value); node('copy-invite').textContent = 'Copied'; } catch { node('invite-url').select(); node('copy-invite').textContent = 'Select and copy the link above'; } });
(async () => { try { const auth = await adminApi('/api/session'); if (!auth.authenticated || auth.workspace) { node('operator-signin').hidden = false; throw new Error('Sign in with the operator account.'); } adminCsrf = auth.csrf; await refreshAdmin(); } catch(error) { node('admin-error').textContent = error.message; } })();
