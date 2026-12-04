// Minimal service worker. The dashboard is read-only and reads every value
// from /api/*, so nothing is cached here: freshness and the offline banner are
// owned by the app. The fetch listener (without respondWith) is what makes the
// page installable, and lets the browser skip the worker's update prompt.
self.addEventListener("fetch", () => {});
