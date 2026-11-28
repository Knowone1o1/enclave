// Enclave pop-ups (task 39). This service worker only handles clicks on Enclave's own
// pop-up notifications: it brings the Enclave window to the front and tells the page which
// button was pressed. It never fetches, caches or stores anything.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));

self.addEventListener("notificationclick", (event) => {
  const n = event.notification;
  n.close();
  const msg = { type: "enclave-popup", action: event.action || "open", data: n.data || {} };
  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const win = wins[0];
    if (!win) return;                       // Enclave isn't running any more: nothing to do
    try { await win.focus(); } catch (e) { /* focus can fail; the page still gets the message */ }
    win.postMessage(msg);
  })());
});
