// Minimal offline shell cache for ARO PWA (never caches /api/ or tokens).
self.addEventListener("install", (ev) => {
  self.skipWaiting();
});
self.addEventListener("fetch", (ev) => {
  if (ev.request.url.includes("/api/") || ev.request.url.includes("/webhooks/")) return;
});
