// Riceve il CSV o il PDF da «Condividi» di Android e lo passa alla pagina. Nessuna cache dei dati: tutto il resto va in rete.
"use strict";
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", e => {
  const u = new URL(e.request.url);
  if (e.request.method !== "POST" || !u.pathname.endsWith("/condividi")) return;
  e.respondWith((async () => {
    try {
      const f = (await e.request.formData()).get("file");
      if (f && f.size) await (await caches.open("fa-condiviso")).put("file", new Response(f, {headers: {"X-Nome": encodeURIComponent(f.name || "operazioni.csv")}}));
    } catch (err) { /* la pagina dirà che non è arrivato nessun file */ }
    return Response.redirect(new URL("./#invio", self.registration.scope).href, 303);
  })());
});
