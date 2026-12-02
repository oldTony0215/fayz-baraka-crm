// Oddiy service worker: statik fayllar keshda, sahifalar doim serverdan (internet yo'q bo'lsa — xabar).
const C = 'fayz-v1';
const STATIC = ['/static/style.css', '/static/logo.svg', '/static/icon-192.png'];
self.addEventListener('install', e => { e.waitUntil(caches.open(C).then(c => c.addAll(STATIC))); self.skipWaiting(); });
self.addEventListener('activate', e => { e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== C).map(k => caches.delete(k))))); self.clients.claim(); });
self.addEventListener('fetch', e => {
  const r = e.request;
  if (r.method !== 'GET') return;
  const u = new URL(r.url);
  if (u.origin === location.origin && u.pathname.startsWith('/static/')) {
    e.respondWith(caches.match(r).then(m => m || fetch(r).then(res => { const cp = res.clone(); caches.open(C).then(c => c.put(r, cp)); return res; })));
  } else if (r.mode === 'navigate') {
    e.respondWith(fetch(r).catch(() => new Response('<meta name="viewport" content="width=device-width"><body style="background:#0f1115;color:#eee;font-family:sans-serif;display:grid;place-items:center;height:90vh;text-align:center"><div><h2>Internet yo‘q</h2><p>Aloqani tekshirib, sahifani yangilang.</p></div>', {headers: {'Content-Type': 'text/html; charset=utf-8'}})));
  }
});
