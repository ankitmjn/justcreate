/* Daily work and occasional setup have separate destinations. */
(() => {
  const q = id => document.getElementById(id);
  let loadVersion = 0;
  const button = (target, label) => `<button class="button secondary" data-view="${target}">${label}</button>`;
  const heading = (title, copy) => `<div class="page-heading"><div><h1>${title}</h1><p class="heading-copy">${copy}</p></div></div>`;
  q('mobile-menu').addEventListener('click', () => {
    const open = document.querySelector('.sidebar').classList.toggle('menu-open');
    q('mobile-menu').setAttribute('aria-expanded', String(open));
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && document.querySelector('.sidebar').classList.contains('menu-open')) {
      document.querySelector('.sidebar').classList.remove('menu-open');
      q('mobile-menu').setAttribute('aria-expanded', 'false');
      q('mobile-menu').focus();
    }
  });
  function settings() {
    q('view-settings').innerHTML = heading('Settings', 'Manage your connected accounts and reminder preferences.') +
      `<div class="workspace-settings">
        <section class="brand-panel"><h2>Connected accounts</h2><p>Manage Instagram, Gmail and WhatsApp.</p>${button('brands-connections', 'Manage connections')}</section>
        <section class="brand-panel"><h2>Reminders</h2><p>Choose when you receive deadline and payment reminders.</p>${button('reminders', 'Manage reminders')}</section>
        <section class="brand-panel"><h2>Install & notifications</h2><p>Add JustCreate to your home screen and choose alerts for brand enquiries and payments.</p>${button('notifications', 'Set up this device')}</section>
        <section class="brand-panel"><h2>Private demo</h2><p>Test on a dedicated post using only your verified personal account. Off by default.</p><button type="button" class="button secondary" data-open-demo>Set up demo mode</button></section>
      </div>`;
  }
  async function home() {
    const token = ++loadVersion;
    q('view-home').innerHTML = heading('Your day, at a glance', 'Pick up where you left off.') + '<p role="status">Loading your next steps…</p>';
    try {
      const [brands, reminders] = await Promise.all([api('/api/brands'), api('/api/business/reminders')]);
      if (token !== loadVersion || view !== 'home') return;
      const replies = brands.deals.filter(d => d.drafts && !['inbox','paid','declined','archived'].includes(d.stage));
      const notes = reminders.notifications;
      const name = d => d.brand || d.subject || d.name || 'New enquiry';
      q('view-home').innerHTML = heading('Your day, at a glance', 'Replies to review, upcoming work, and payments to follow up.') +
        `<div class="home-actions"><button class="button primary" data-inv="new">New invoice</button><button class="button secondary" data-action="new">New automation</button></div>
        <div class="home-grid"><section class="brand-panel"><div class="workspace-section-heading"><h2>Replies to review <span class="quiet-count">${replies.length}</span></h2>${button('brands', 'All deals')}</div>
        ${replies.length ? replies.slice(0,5).map(d => `<button class="home-task" data-home-deal="${esc(d.id)}"><span><strong>${esc(name(d))}</strong><small>${esc(d.channel === 'email' ? 'Email' : d.channel === 'instagram' ? 'Instagram' : d.channel === 'whatsapp' ? 'WhatsApp' : 'Imported enquiry')}</small></span><span>Review reply →</span></button>`).join('') : '<p class="workspace-empty">No replies waiting. New campaign enquiries appear in Brand deals.</p>'}</section>
        <section class="brand-panel"><div class="workspace-section-heading"><h2>Coming up <span class="quiet-count">${notes.length}</span></h2>${button('reminders', 'All reminders')}</div>
        ${notes.length ? notes.slice(0,5).map(n => `<button class="home-task" data-home-reminder="${esc(n.id)}"><span><strong>${esc(n.title)}</strong><small>${esc(n.detail)}</small></span><span class="${n.phase === 'overdue' ? 'danger-text' : ''}">${esc(n.phase === 'overdue' ? 'Overdue' : n.phase === 'today' ? 'Today' : n.due)}</span></button>`).join('') : '<p class="workspace-empty">No upcoming reminders. Add a date to a deal or create a reminder when you need one.</p>'}</section></div>
        ${!brands.deals.length ? `<section class="brand-panel home-start"><div><h2>Make this workspace yours</h2><p>Connect the inbox where brands reach you. You can also start with an invoice or an automation.</p></div>${button('settings', 'Open settings')}</section>` : ''}`;
      q('view-home').querySelectorAll('[data-home-reminder]').forEach(el => el.addEventListener('click', async () => {
        const n = notes.find(note => note.id === el.dataset.homeReminder);
        try {
          if (n.invoice_id) await window.invoiceOpen(n.invoice_id);
          else if (n.deal_id) await window.businessOpenDeal(n.deal_id);
          else navigate('reminders');
        } catch (error) { toast(error.message, true); }
      }));
    } catch (error) {
      if (token === loadVersion && view === 'home') q('view-home').innerHTML = heading('Home', 'Your workspace is ready.') + `<p class="form-error" role="alert">${esc(error.message)}</p>${button('home', 'Try again')}`;
    }
  }
  document.addEventListener('click', async event => {
    const deal = event.target.closest('[data-home-deal]');
    if (deal) try { await window.brandOpenDeal(deal.dataset.homeDeal); } catch (error) { toast(error.message, true); }
  });
  window.addEventListener('replylane:view', event => {
    if (event.detail === 'home') home(); else ++loadVersion;
    if (event.detail === 'settings') settings();
  });
})();
