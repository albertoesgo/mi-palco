// Mi Palco service worker. __BUILD__ lo sustituye el workflow por el commit publicado,
// así cada despliegue con cambios de código estrena versión.
const VERSION = "mi-palco-__BUILD__";
const DATA = "mi-palco-datos";
const SHELL = ["./", "manifest.webmanifest", "icons/icon-192.png", "icons/icon-512.png", "icons/apple-touch-icon.png"];

self.addEventListener("install", e => {
  // sin skipWaiting: la página avisa y el usuario decide cuándo actualizar
  e.waitUntil(caches.open(VERSION).then(c => c.addAll(SHELL.map(u => new Request(u, { cache: "reload" })))));
});
self.addEventListener("message", e => { if (e.data === "activar") self.skipWaiting(); });
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== VERSION && k !== DATA).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});

const save = (cache, key, res) => { const copy = res.clone(); return caches.open(cache).then(c => c.put(key, copy)).catch(() => {}); };

self.addEventListener("fetch", e => {
  const req = e.request, url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== location.origin) return;

  // escudos (1,4 MB): primero la copia, y se renuevan por detrás
  if (url.pathname.endsWith("/logos.json")) {
    const net = fetch(req).then(res => { if (res.ok) e.waitUntil(save(DATA, url.pathname, res)); return res; });
    e.waitUntil(net.catch(() => {}));
    e.respondWith(caches.match(url.pathname).then(hit => hit || net));
    return;
  }
  // datos: siempre la red; sin conexión, la última copia
  if (url.pathname.endsWith(".json")) {
    e.respondWith(fetch(req).then(res => { if (res.ok) e.waitUntil(save(DATA, url.pathname, res)); return res; })
      .catch(() => caches.match(url.pathname).then(hit => hit || Response.error())));
    return;
  }
  // app: la copia de esta versión
  e.respondWith(caches.open(VERSION).then(c => c.match(req.mode === "navigate" ? "./" : req, { ignoreSearch: true })).then(hit => hit || fetch(req)));
});
