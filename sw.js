/* todo service worker: the app opens offline.
   Online: always the server's current files (network first; the cached copy is refreshed).
   Offline: the last copy of the shell. The API is never cached here: app.js keeps the lists and an
   offline queue of edits in localStorage and syncs them when the network is back. */
const SHELL = 'todo-shell-v3';
const FILES = ['./', 'app.js', 'style.css', 'manifest.webmanifest', 'icon.svg', 'apple-touch-icon.png', 'icon-192.png'];
// The shared style kit lives outside this scope, but the page's requests for it pass through here, so it works offline too.
const KIT = ['/ui/thauyel.css?v=2', '/ui/theme.js?v=2', '/ui/fonts/departure-mono.woff2'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(SHELL).then((c) => Promise.all([c.addAll(FILES), ...KIT.map((u) => c.add(u).catch(() => {}))])).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k.startsWith('todo-shell-') && k !== SHELL).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  const scope = new URL(self.registration.scope);
  if (url.origin !== scope.origin || !(url.pathname.startsWith(scope.pathname) || url.pathname.startsWith('/ui/'))) return;
  if (url.pathname.startsWith(scope.pathname + 'api/')) return;   // live data: app.js handles offline
  e.respondWith((async () => {
    const cache = await caches.open(SHELL);
    const key = req.mode === 'navigate' ? './' : req;
    try {
      const res = await fetch(req);
      if (res.ok) cache.put(key, res.clone());
      return res;
    } catch (err) {
      const hit = (await cache.match(key, { ignoreSearch: true })) || (req.mode === 'navigate' ? await cache.match('./') : null);
      if (hit) return hit;
      throw err;
    }
  })());
});
