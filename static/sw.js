// Vaani's service worker. It lets a phone install Vaani as an app, and open it without a network.
// - The page: network first, so a new version always shows; the last copy is kept for starting offline.
// - Icons and the manifest: from the cache.
// - Money, sign-in and voice (/api/...) never come from the cache, and nothing else is touched.
const CACHE = "vaani-app-v1";
const SHELL = ["/", "/manifest.webmanifest", "/static/icons/icon-192.png", "/static/icons/icon-512.png", "/static/icons/maskable-512.png"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", e => {
  e.waitUntil(caches.keys()
    .then(keys => Promise.all(keys.filter(k => k.startsWith("vaani-app-") && k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", e => {
  const req = e.request, url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  if (req.mode === "navigate") {
    e.respondWith(fetch(req).then(res => {
      if (res.ok) { const copy = res.clone(); caches.open(CACHE).then(c => c.put("/", copy)); }
      return res;
    }).catch(() => caches.match("/")));
    return;
  }
  if (url.pathname === "/manifest.webmanifest" || url.pathname.startsWith("/static/icons/")) {
    e.respondWith(caches.match(req).then(hit => hit || fetch(req)));
  }
});
