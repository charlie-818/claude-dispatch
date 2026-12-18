/* The Yard — service worker. Handles Web Push while the app is closed. */
self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));

self.addEventListener('push', event => {
  let d = {};
  try { d = event.data ? event.data.json() : {}; } catch (_) {}
  const title = d.title || 'The Yard';
  const opts = {
    body: d.body || '',
    tag: d.tag || 'yard',
    renotify: true,
    icon: '/icons/icon-192.png',
    // monochrome silhouette — Android tints the alpha, an opaque icon is a box
    badge: '/icons/icon-badge-096.png',
    data: { uuid: d.uuid || '', screen: d.screen || '' }
  };
  // Report every push back to the server log: did it reach the phone, what
  // does the browser say about permission, and did showing it throw? A phone
  // has no console, and "accepted by FCM but never seen" is otherwise a guess.
  const report = msg => fetch('/api/clientlog', {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({msg: '[sw] ' + msg})}).catch(() => {});
  const perm = (self.Notification && Notification.permission) || '?';
  event.waitUntil(self.registration.showNotification(title, opts)
    .then(() => report(`push shown: ${title} (permission ${perm})`))
    .catch(e => report(`push NOT shown: ${title} (permission ${perm}): ${e && e.message || e}`)));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const uuid = event.notification.data && event.notification.data.uuid;
  const screen = event.notification.data && event.notification.data.screen;
  const url = uuid ? '/?pane=' + encodeURIComponent(uuid)
    : screen ? '/?screen=' + encodeURIComponent(screen) : '/';
  event.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    // focus an existing tab if we have one, else open a new one
    for (const c of all) {
      if ('focus' in c) {
        c.focus();
        if (uuid && 'postMessage' in c) c.postMessage({ type: 'open-pane', uuid });
        else if (screen && 'postMessage' in c) c.postMessage({ type: 'open-screen', screen });
        return;
      }
    }
    if (self.clients.openWindow) return self.clients.openWindow(url);
  })());
});
