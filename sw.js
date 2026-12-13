// Saltmarket service worker. Pages: network first (so updates arrive), everything else: cache first.
const CACHE = 'saltmarket-20261212-1645-c534ec70';
const LIB = 'https://cdn.jsdelivr.net/npm/ggwave@0.4.0/ggwave.js';
const CORE = ['./', 'index.html', 'manifest.webmanifest', 'icon-192.png', 'icon-512.png', 'apple-touch-icon.png'];
self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(async c => {
    await c.addAll(CORE);
    try { const r = await fetch(LIB, {mode: 'cors'}); if (r.ok) await c.put(LIB, r); } catch (_) {}
  }).then(() => self.skipWaiting()));
});
self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(ks => Promise.all(ks.filter(k => k !== CACHE).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener('fetch', e => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.hostname.endsWith('ntfy.sh') || url.hostname.startsWith('game-relay.')) return;   // live relay and alerts: never cache
  if (req.mode === 'navigate') {
    e.respondWith(fetch(req).then(r => { if (r.ok) { const copy = r.clone(); caches.open(CACHE).then(c => c.put('index.html', copy)); } return r; })
      .catch(() => caches.match('index.html', {ignoreSearch: true})));
    return;
  }
  e.respondWith(caches.open(CACHE).then(async c => {
    const hit = await c.match(req, {ignoreSearch: url.origin === location.origin});
    if (hit) return hit;
    try { const r = await fetch(req); if (r.ok || r.type === 'opaque') c.put(req, r.clone()); return r; }
    catch (_) { return url.origin === location.origin ? c.match('index.html') : Response.error(); }
  }));
});
