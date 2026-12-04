/* Jobs Radar service worker: app shell cached for offline use,
   listings fetched fresh when online and kept for offline viewing. */
const CACHE = "jobs-radar-v1";
const SHELL = ["./", "index.html", "manifest.webmanifest", "icon-192.png", "icon-512.png"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", e => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  const fresh = url.pathname.endsWith("/jobs.json") || req.mode === "navigate" || url.pathname.endsWith("/index.html");
  if (fresh) {
    // network first, so listings and page updates show as soon as you are online
    e.respondWith(fetch(req).then(r => {
      const copy = r.clone(); caches.open(CACHE).then(c => c.put(url.pathname.endsWith("/jobs.json") ? "jobs.json" : req, copy)); return r;
    }).catch(() => caches.match(url.pathname.endsWith("/jobs.json") ? "jobs.json" : req, {ignoreSearch: true})
      .then(r => r || caches.match("index.html"))));
    return;
  }
  // everything else (icons, fonts): cache first, then network
  e.respondWith(caches.match(req).then(hit => hit || fetch(req).then(r => {
    if (r.ok || r.type === "opaque") { const copy = r.clone(); caches.open(CACHE).then(c => c.put(req, copy)); }
    return r;
  })));
});
