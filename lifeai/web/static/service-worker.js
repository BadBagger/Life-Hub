// Minimal service worker -- exists mainly to satisfy Chrome's PWA
// installability criteria (a registered SW handling fetch, alongside the
// manifest) so "Add to Home Screen" gives a real standalone app icon
// instead of a plain browser bookmark.
//
// Deliberately only caches the static app shell (HTML/CSS/JS/icons/
// manifest) -- never /api/* -- so fridge/chat/etc. data is always fetched
// live and never served stale from cache.

const CACHE_NAME = "lifehub-shell-v1";
const SHELL_FILES = [
  "/",
  "/static/style.css",
  "/static/app.js",
  "/static/manifest.json",
  "/static/assets/icon-192.png",
  "/static/assets/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_FILES))
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);

  // Never intercept API calls or the login endpoint -- always live, never cached.
  if (event.request.method !== "GET" || url.pathname.startsWith("/api/")) {
    return;
  }

  // Cache-first for the static shell, falling back to network (and
  // refreshing the cache) for anything else same-origin.
  event.respondWith(
    caches.match(event.request).then((cached) => {
      if (cached) return cached;
      return fetch(event.request).then((response) => {
        if (response.ok) {
          const copy = response.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(event.request, copy));
        }
        return response;
      });
    })
  );
});
