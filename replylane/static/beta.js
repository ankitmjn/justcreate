'use strict';
const el = id => document.getElementById(id);
const signup = location.pathname === '/beta/signup';
const joining = signup || location.pathname === '/beta/join';
const resetting = location.pathname === '/beta/reset';
// Personal invitations and resets are single use. A shared link can be reopened
// on refresh. Its fragment stays out of request URLs and referrers.
const inviteToken = location.hash.slice(1);
if (inviteToken && !signup) history.replaceState(null, '', location.pathname);
let formCsrf = '';
async function betaApi(path, data) {
  const response = await fetch(path, {credentials:'same-origin', method:data ? 'POST' : 'GET', headers:{'Content-Type':'application/json', 'X-CSRF-Token':formCsrf}, ...(data ? {body:JSON.stringify(data)} : {})});
  const result = await response.json().catch(() => ({}));
  if (!response.ok || !Object.keys(result).length) throw new Error(result.error || 'We could not reach JustCreate. Please try again.');
  return result;
}
if (joining || resetting) {
  el('form-title').textContent = resetting ? 'A fresh password.' : 'Make yourself at home.';
  el('form-description').textContent = resetting ? 'Set a new password for your private creator workspace.' : 'Create your account and start with a workspace of your own.';
  el('name-field').hidden = !joining;
  el('beta-name').required = joining;
  el('password-help').hidden = false;
  el('confirm-field').hidden = false;
  el('beta-confirm').required = true;
  el('beta-password').minLength = 14;
  el('beta-password').autocomplete = 'new-password';
  el('beta-password').setAttribute('aria-describedby', 'password-help');
  el('agreement-field').hidden = !joining;
  el('beta-agreement').required = joining;
  el('beta-submit').textContent = resetting ? 'Save new password' : 'Create my workspace';
  el('invite-note').textContent = 'This link is personal and can be used once. Use the email address that received the invitation.';
}
if (signup) {
  document.body.classList.add('signup');
  document.title = 'Join the creator beta · JustCreate';
  document.querySelector('.signup-tag').hidden = false;
  el('form-title').textContent = 'Join the creator beta';
  el('form-description').textContent = 'Try JustCreate for free. We’ll use your handle for a separate Instagram tester invite.';
  el('handle-field').hidden = false;
  el('beta-instagram').required = true;
  el('beta-instagram').addEventListener('input', event => {
    event.target.value = event.target.value.replace(/^@/, '');
  });
  el('invite-note').hidden = true;
  el('signup-login').hidden = false;
  el('beta-form').hidden = true;
}
el('beta-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (el('beta-submit').disabled) return;
  el('beta-error').textContent = '';
  el('beta-submit').disabled = true;
  const label = el('beta-submit').textContent;
  try {
    const data = {email:el('beta-email').value.trim(), password:el('beta-password').value};
    if (joining || resetting) {
      if (data.password !== el('beta-confirm').value) throw new Error('The passwords do not match.');
      Object.assign(data, {token:inviteToken, name:el('beta-name').value.trim(), agreement:el('beta-agreement').checked});
    }
    if (signup) {
      data.instagram = el('beta-instagram').value.trim();
      el('beta-submit').textContent = 'Creating your workspace…';
    }
    const action = signup ? 'signup' : joining || resetting ? 'accept' : 'login';
    await betaApi('/api/beta/' + action, data);
    el('beta-password').value = '';
    el('beta-confirm').value = '';
    if (!signup) return location.assign('/');
    history.replaceState(null, '', '/beta');
    el('beta-form').hidden = true;
    el('signup-login').hidden = true;
    el('form-title').textContent = 'Your workspace is ready';
    el('form-title').setAttribute('tabindex', '-1');
    el('form-title').focus();
    el('form-description').textContent = 'You can start with campaigns and invoices now. Before connecting Instagram, accept the separate tester invitation from Replylane, our app on Meta.';
    el('continue-link').hidden = false;
  } catch (error) {
    el('beta-error').textContent = error.message;
    el('beta-submit').textContent = label;
    el('beta-submit').disabled = false;
  }
});
(async () => {
  try {
    const auth = await betaApi('/api/beta/session');
    formCsrf = auth.csrf;
    if (!signup && (joining || resetting) && !inviteToken) throw new Error('Open the full link you received from the person who invited you.');
    if (signup) {
      await betaApi('/api/beta/signup/check', {token:inviteToken});
      el('beta-form').hidden = false;
    }
    el('beta-submit').disabled = false;
    if (auth.user && !joining && !resetting) {
      el('session-notice').hidden = false;
      el('session-notice').textContent = 'Signed in as ' + auth.user.email + '.';
      el('continue-link').hidden = false;
    }
  } catch (error) {
    if (signup) {
      el('form-title').textContent = 'Signup unavailable';
      el('form-description').hidden = true;
    }
    el('beta-error').textContent = error.message;
  }
})();
