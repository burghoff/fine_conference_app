/* Keeps the opener page (index.html, beside this file) available without a
   connection, so that a conference saved in the browser still opens when the
   network is poor or absent.

   It answers for that one page and nothing else. The page is served from the
   copy kept here whenever there is one, and a fresh copy is fetched in the
   background for the next visit; so a change to the page shows up on the
   second load after it is published. */
"use strict";

const CACHE = "fca-opener-1";
const PAGE = new URL("./", self.registration.scope).href;

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE)
      .then((cache) => cache.add(new Request(PAGE, { cache: "no-cache" })))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE && k.startsWith("fca-opener-")).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET" || req.mode !== "navigate") return;
  const url = new URL(req.url);
  const here = url.origin + url.pathname;          // (the ?c=… part does not change which page it is)
  if (here !== PAGE && here !== PAGE + "index.html") return;

  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    const fresh = fetch(new Request(PAGE, { cache: "no-cache" })).then((resp) => {
      if (resp.ok) cache.put(PAGE, resp.clone());
      return resp;
    });
    const kept = await cache.match(PAGE);
    if (kept) {
      event.waitUntil(fresh.catch(() => {}));
      return kept;
    }
    return fresh;
  })());
});
