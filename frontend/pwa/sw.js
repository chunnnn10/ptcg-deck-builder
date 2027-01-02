'use strict';
// Retirement update at the original URL. No fetch handler, new caches, page
// reloads or access to editor/guest documents. Other apps share this origin.
self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil((async () => {
    try {
        const kits = (await caches.keys()).filter(key => key.startsWith('ptcg-hub:studio-kit:'));
        await Promise.all(kits.map(key => caches.delete(key)));
    } finally {
        await self.registration.unregister();
    }
})()));
