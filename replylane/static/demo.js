/* Private demo setup. Identity can only be verified by the server. */
(() => {
  const dialog = document.getElementById('demo-dialog');
  const form = document.getElementById('demo-form');
  const q = name => form.elements.namedItem(name);
  const status = document.getElementById('demo-status');
  const error = document.getElementById('demo-error');
  const toggle = document.getElementById('demo-toggle');
  let saved = null, busy = false, dirty = false;
  function display(data) {
    saved = data;
    q('username').value = data.username;
    q('media_id').replaceChildren(new Option('Choose an unused post or Reel', ''));
    data.posts.forEach(post => q('media_id').append(new Option(post.caption || post.id, post.id)));
    q('media_id').value = data.media_id;
    q('keywords').value = data.keywords.join(', ');
    q('message').value = data.message;
    q('link').value = data.link;
    q('public_reply_enabled').checked = data.public_reply_enabled;
    q('public_reply_options').value = data.public_reply_options.join('\n');
    status.textContent = data.enabled ? 'Demo mode is on. Only new eligible comments from your verified account on this post can receive a reply.'
      : data.identity_verified ? 'Identity verified. Demo mode is off. Enable it, then add a new comment to test the reply.'
      : data.status === 'identity_ambiguous' ? 'Identity could not be matched safely. Demo mode is off. Save the settings again to verify your account.'
      : data.status === 'not_configured' ? 'Demo mode is off. Save your username, an unused post and the reply below.'
      : 'Demo mode is off. Add a new comment to the selected post from your personal account, then check verification. That comment will not receive a demo reply.';
    toggle.textContent = data.enabled ? 'Turn demo off' : 'Enable demo mode';
    toggle.disabled = !data.enabled && !data.identity_verified;
    dirty = false;
  }
  async function run(action) {
    if (busy) return;
    busy = true; error.textContent = '';
    form.querySelectorAll('button').forEach(button => { button.disabled = true; });
    try { display(await action()); }
    catch (failure) { error.textContent = failure.message; }
    finally {
      busy = false;
      form.querySelectorAll('button').forEach(button => { button.disabled = false; });
      toggle.disabled = !saved || (!saved.enabled && (!saved.identity_verified || dirty));
    }
  }
  document.addEventListener('click', event => {
    if (!event.target.closest('[data-open-demo]')) return;
    saved = null; dirty = false; toggle.disabled = true;
    ['username', 'keywords', 'message', 'link', 'public_reply_options'].forEach(name => { q(name).value = ''; });
    q('media_id').replaceChildren(); q('public_reply_enabled').checked = false;
    status.textContent = 'Loading private demo settings…';
    dialog.showModal();
    run(() => api('/api/demo'));
  });
  form.addEventListener('input', () => {
    dirty = true;
    if (!saved?.enabled) toggle.disabled = true;
    status.textContent = 'Unsaved changes. Saving turns demo mode off and requires a new identity verification.';
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    run(() => api('/api/demo', {method: 'PUT', body: JSON.stringify({
      username: q('username').value, media_id: q('media_id').value,
      match_mode: 'keywords', keywords: q('keywords').value.split(',').map(x => x.trim()).filter(Boolean),
      message: q('message').value, link: q('link').value,
      public_reply_enabled: q('public_reply_enabled').checked,
      public_reply_options: q('public_reply_options').value.split('\n').map(x => x.trim()).filter(Boolean),
    })}));
  });
  toggle.addEventListener('click', () => {
    if (!saved || (!saved.enabled && (dirty || !saved.identity_verified))) return;
    run(() => api('/api/demo/enabled', {method: 'POST', body: JSON.stringify({enabled: !saved.enabled, revision: saved.revision})}));
  });
  document.getElementById('demo-refresh').addEventListener('click', () => {
    if (dirty) { error.textContent = 'Save your changes before checking verification.'; return; }
    run(() => api('/api/demo'));
  });
  document.getElementById('demo-close').addEventListener('click', () => dialog.close());
})();
