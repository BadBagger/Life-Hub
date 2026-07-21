// Minimal service worker -- exists mainly to satisfy Chrome's PWA
// installability criteria (a registered SW handling fetch, alongside the
// manifest) so "Add to Home Screen" gives a real standalone app icon
// instead of a plain browser bookmark.
//
// Deliberately only caches the static app shell (HTML/CSS/JS/icons/
// manifest) -- never /api/* -- so fridge/chat/etc. data is always fetched
// live and never served stale from cache.
//
// IMPORTANT: bump CACHE_NAME whenever this file changes, even if the only
// actual edit is to app.js/index.html/style.css. Browsers only re-check a
// service worker for updates by byte-diffing *this script* -- changing the
// files it caches does nothing on its own, since this script's own bytes
// are unchanged. Without a version bump here, a device that already
// installed the SW keeps serving whatever it cached at install time
// indefinitely, no matter how many times the server-side files are fixed.
// (Learned the hard way: a real fix shipped and re-verified server-side
// kept failing on one device because of exactly this.)
const CACHE_NAME = "lifehub-shell-v3";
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

  // Network-first: this app is under active development, so always prefer
  // the live version over anything cached, and only fall back to cache if
  // the network is actually unreachable (offline). Cache-first was the
  // original choice and is the "textbook" PWA pattern, but it means every
  // shipped fix silently never reaches an already-installed device unless
  // this script's own bytes also change (see CACHE_NAME note above) --
  // too easy to get wrong during fast iteration. Network-first trades a
  // little offline robustness for "reload always gets the latest," which
  // matters more right now.
  event.respondWith(
    fetch(event.request)
      .then((response) => {
        if (response.ok) {
          const copy = response.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(event.request, copy));
        }
        return response;
      })
      .catch(() => caches.match(event.request))
  );
});
