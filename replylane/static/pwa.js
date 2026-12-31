/* Installation is available without sign in. Push always requires a user action. */
(() => {
  let installPrompt = null, registration = null, info = null, subscription = null;
  let busy = false, started = false, pendingUrl = location.href, notice = '';
  const standalone = () => matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  const ios = () => /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const supported = () => window.isSecureContext && 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
  const q = id => document.getElementById(id);
  const ready = window.isSecureContext && 'serviceWorker' in navigator
    ? navigator.serviceWorker.register('/sw.js', {scope: '/', updateViaCache: 'none'}).then(async reg => {
      registration = reg;
      await navigator.serviceWorker.ready;
      return reg;
    }).catch(() => { notice = 'Installation could not finish. Check your connection and reopen JustCreate.'; return null; })
    : Promise.resolve(null);

  window.addEventListener('beforeinstallprompt', event => { event.preventDefault(); installPrompt = event; render(); });
  window.addEventListener('appinstalled', () => { installPrompt = null; render(); });
  function connectivity() {
    const banner = q('connection-status');
    if (banner) banner.hidden = navigator.onLine;
  }
  window.addEventListener('online', connectivity);
  window.addEventListener('offline', connectivity);
  connectivity();
  if (window.visualViewport) {
    const keyboard = () => document.body.classList.toggle('keyboard-open',
      /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '') &&
      window.innerHeight - visualViewport.height > 120);
    visualViewport.addEventListener('resize', keyboard);
    document.addEventListener('focusout', () => setTimeout(keyboard, 100));
  }

  function installCopy() {
    if (standalone()) return '<p class="pwa-installed">Installed on this device</p><p>Open JustCreate from your home screen whenever you need it.</p>';
    if (installPrompt) return '<p>Keep your workspace one tap away with its own home screen icon.</p><button type="button" class="button primary" data-pwa="install">Install JustCreate</button>';
    if (ios()) return '<p>In Safari, tap <strong>Share</strong>, then <strong>Add to Home Screen</strong>. Open the installed app to enable notifications.</p>';
    return '<p>Open your browser menu and choose <strong>Install app</strong> or <strong>Add to Home Screen</strong>. If it is unavailable, open JustCreate in Chrome, Edge or Safari.</p>';
  }
  function reason() {
    if (!window.isSecureContext) return 'Open your secure JustCreate address to install the app and enable notifications.';
    if (ios() && !standalone()) return 'Install JustCreate on your home screen first, then open it to turn on notifications. iPhone requires iOS 16.4 or later.';
    if (!supported()) return 'Push notifications are unavailable in this browser. Try a current version of Safari, Chrome, Firefox or Edge.';
    if (Notification.permission === 'denied') return 'Notifications are blocked. Allow them in your browser or device settings, then return here.';
    if (!info) return 'Checking notification settings…';
    if (!info.available) return 'Push notifications are available in your live workspace. This sandbox does not send notifications.';
    if (!registration) return 'Installation is still getting ready. Check your connection and reopen this screen.';
    return '';
  }
  function render() {
    const container = q('view-notifications');
    if (!container || typeof esc !== 'function') return;
    const blocked = reason(), enabled = info?.enabled && Notification.permission === 'granted';
    const hour = String(info?.payment_hour ?? 9).padStart(2, '0') + ':00';
    container.innerHTML = `<div class="page-heading"><div><p class="eyebrow">YOUR WORK, WITH YOU</p><h1>Install & notifications</h1><p class="heading-copy">Your workspace, one tap away. Choose what gets your attention.</p></div></div>
      <div class="pwa-grid"><section class="brand-panel pwa-install"><img src="/static/pwa/icon-192.png" width="64" height="64" alt=""><h2>JustCreate on your phone</h2>${installCopy()}<p class="field-hint">Your enquiries and payments stay in sync. An internet connection is needed to work.</p></section>
      <section class="brand-panel"><div class="pwa-heading"><h2>Notifications on this device</h2><span class="pwa-status ${enabled ? 'is-on' : ''}">${enabled ? 'On' : 'Off'}</span></div>
      <p>Get a quiet heads up when a brand reaches out or a payment needs attention.</p>
      <label class="pwa-choice"><input id="push-brand" type="checkbox" ${!info || info.brand_enquiries || !info.enabled ? 'checked' : ''} ${busy ? 'disabled' : ''}><span><strong>New brand enquiries</strong><small>New recognised enquiries from your connected inboxes. Existing conversations are not replayed.</small></span></label>
      <label class="pwa-choice"><input id="push-payment" type="checkbox" ${!info || info.payment_reminders || !info.enabled ? 'checked' : ''} ${busy ? 'disabled' : ''}><span><strong>Payment reminders</strong><small>Once when upcoming, due today, and overdue, after ${hour} India time. Paid and snoozed items are excluded.</small></span></label>
      <p class="field-hint">Alerts show a general message. Brand names, private messages and payment amounts stay inside JustCreate.</p>
      ${blocked ? `<p class="pwa-help" role="status">${esc(blocked)}</p>` : ''}
      <div class="pwa-actions"><button type="button" class="button primary" data-pwa="enable" ${blocked || busy ? 'disabled' : ''}>${busy ? 'Saving…' : enabled ? 'Save preferences' : 'Enable notifications'}</button>
      ${enabled ? `<button type="button" class="button secondary" data-pwa="test" ${busy ? 'disabled' : ''}>Send a test</button><button type="button" class="text-button" data-pwa="disable" ${busy ? 'disabled' : ''}>Turn off on this device</button>` : ''}</div>
      <p class="pwa-feedback" role="status" aria-live="polite">${esc(notice || info?.error || '')}</p>
      <button type="button" class="text-button" data-view="reminders">Change reminder timing</button>
      </section></div>`;
  }
  async function device(action, extra = {}) {
    return api('/api/push/device', {method: 'POST', body: JSON.stringify({action, subscription: subscription.toJSON(), ...extra})});
  }
  async function sync() {
    info = await api('/api/push');
    await ready;
    subscription = registration && supported() ? await registration.pushManager.getSubscription() : null;
    if (subscription) {
      info = await device('inspect');
      if (Notification.permission !== 'granted' && info.enabled) info = await device('unsubscribe');
    }
    render();
  }
  async function openNotification(raw) {
    const url = new URL(raw, location.origin);
    if (url.origin !== location.origin) return;
    if (!url.searchParams.has('push_workspace')) return;
    pendingUrl = raw;
    if (!info || q('workspace')?.hidden) return;
    const current = await api('/api/push');
    if (url.searchParams.get('push_workspace') !== current.workspace) {
      toast('This notification belongs to another workspace. Sign in to that creator account to open it.', true);
      return;
    }
    const invoice = url.searchParams.get('push_invoice'), deal = url.searchParams.get('push_deal');
    const destination = invoice ? 'invoice-editor' : deal ? 'deal-workspace' : url.searchParams.get('push_view') === 'notifications' ? 'notifications' : 'reminders';
    // A notification can open a different record in the same editor. First
    // leave the editor so its existing unsaved change protection still runs.
    if (navigate(invoice || deal ? 'home' : destination) === false) return;
    try {
      if (invoice) await window.invoiceOpen(invoice);
      else if (deal) await window.brandOpenDeal(deal);
      pendingUrl = '';
      const clean = new URL(location.href);
      for (const key of [...clean.searchParams.keys()]) if (key.startsWith('push_')) clean.searchParams.delete(key);
      history.replaceState(null, '', clean.pathname + clean.search + clean.hash);
      try { sessionStorage.removeItem('justcreate:pending-notification'); } catch {}
    } catch (error) {
      navigate(invoice ? 'invoices' : 'brands');
      toast(error.message, true);
    }
  }
  if ('serviceWorker' in navigator) navigator.serviceWorker.addEventListener('message', event => {
    if (event.data?.type !== 'justcreate:notification') return;
    const url = new URL(event.data.url, location.origin);
    if (url.origin !== location.origin) return;
    pendingUrl = url.href;
    try { sessionStorage.setItem('justcreate:pending-notification', pendingUrl); } catch {}
    if (typeof api === 'function') openNotification(pendingUrl).catch(error => toast(error.message, true));
  });
  try {
    if (new URL(pendingUrl).searchParams.has('push_workspace')) sessionStorage.setItem('justcreate:pending-notification', pendingUrl);
    else pendingUrl = sessionStorage.getItem('justcreate:pending-notification') || '';
  } catch {}

  async function start() {
    if (started) return;
    started = true;
    try { await sync(); if (pendingUrl) await openNotification(pendingUrl); }
    catch { notice = 'Could not load notification settings. Check your connection and try again.'; started = false; render(); }
  }
  document.addEventListener('click', async event => {
    const action = event.target.closest('[data-pwa]')?.dataset.pwa;
    if (!action || busy) return;
    if (action === 'install') {
      if (installPrompt) { const prompt = installPrompt; installPrompt = null; await prompt.prompt(); await prompt.userChoice; render(); }
      return;
    }
    const brand = q('push-brand').checked, payment = q('push-payment').checked;
    // Request permission directly inside the click, before any awaited I/O.
    const permission = action === 'enable' && supported() && (brand || payment)
      ? Notification.requestPermission() : null;
    busy = true; notice = ''; render();
    try {
      if (action === 'enable') {
        if (!brand && !payment) {
          if (subscription) info = await device('unsubscribe');
          notice = 'Notifications are off on this device.';
        } else {
          if (await permission !== 'granted') throw new Error('Notifications were not enabled. You can change this in your device settings.');
          await ready;
          const bytes = Uint8Array.from(atob(info.public_key.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
          subscription = await registration.pushManager.getSubscription();
          if (subscription && subscription.options.applicationServerKey &&
              btoa(String.fromCharCode(...new Uint8Array(subscription.options.applicationServerKey))).replace(/=/g, '').replace(/\+/g, '-').replace(/\//g, '_') !== info.public_key) {
            await subscription.unsubscribe(); subscription = null;
          }
          subscription ||= await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: bytes});
          info = await device('subscribe', {brand_enquiries: brand, payment_reminders: payment});
          notice = 'Your notification preferences are saved on this device.';
        }
      } else if (action === 'disable') {
        info = await device('unsubscribe');
        notice = 'Notifications are off on this device.';
      } else if (action === 'test') {
        const result = await device('test');
        notice = result.ok ? 'Test accepted by the push service. Check your notifications.' : 'The push service could not confirm the test. Try enabling notifications again.';
      }
    } catch (error) { notice = error.message; }
    finally { busy = false; render(); }
  });
  window.addEventListener('replylane:view', event => {
    if (event.detail === 'notifications') { render(); if (!busy) sync().catch(() => { notice = 'Could not refresh settings. Check your connection and reopen this screen.'; render(); }); }
  });
  window.justCreatePwa = {start, beforeLogout: async () => {
    if (subscription && info?.enabled) await device('unsubscribe');
    if (registration) for (const n of await registration.getNotifications()) n.close();
    try { sessionStorage.removeItem('justcreate:pending-notification'); } catch {}
  }};
})();
