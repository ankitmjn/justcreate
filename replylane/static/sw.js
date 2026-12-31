/* Only public offline assets are cached. Never cache workspace HTML or API data. */
const CACHE = 'justcreate-offline-v1';
const OFFLINE = '/static/offline.html';
const ASSETS = [OFFLINE, '/static/offline.css', '/static/brand/justcreate-icon.svg', '/static/pwa/icon-192.png'];
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(ASSETS)));
});
self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) {
      if (name.startsWith('justcreate-offline-') && name !== CACHE) await caches.delete(name);
    }
    await self.clients.claim();
  })());
});
self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin) return;
  if (event.request.mode === 'navigate') {
    event.respondWith(fetch(event.request).catch(() => caches.match(OFFLINE)));
  } else if (ASSETS.includes(url.pathname)) {
    event.respondWith(fetch(event.request).catch(() => caches.match(url.pathname)));
  }
});
self.addEventListener('push', event => {
  event.waitUntil((async () => {
    let data;
    try { data = event.data.json(); } catch { return; }
    if (!data || typeof data.title !== 'string' || typeof data.body !== 'string') return;
    if (typeof data.expires !== 'number' || data.expires < Date.now() / 1000) return;
    const url = new URL(data.url, self.location.origin);
    if (url.origin !== self.location.origin || url.pathname !== '/') return;
    if ((await self.registration.getNotifications({tag: String(data.tag || 'justcreate')})).length) return;
    await self.registration.showNotification(data.title.slice(0, 100), {
      body: data.body.slice(0, 240), icon: '/static/pwa/icon-192.png',
      badge: '/static/pwa/badge-96.png', tag: String(data.tag || 'justcreate'),
      timestamp: data.timestamp, data: {url: url.href},
    });
  })());
});
self.addEventListener('notificationclick', event => {
  event.notification.close();
  event.waitUntil((async () => {
    const url = new URL(event.notification.data?.url || '/', self.location.origin);
    if (url.origin !== self.location.origin || url.pathname !== '/') return;
    const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
    const existing = windows.find(client => new URL(client.url).origin === self.location.origin);
    if (existing) {
      // Ask the open app to navigate so its unsaved edit checks still apply.
      existing.postMessage({type: 'justcreate:notification', url: url.href});
      await existing.focus();
    } else {
      await self.clients.openWindow(url.href);
    }
  })());
});
