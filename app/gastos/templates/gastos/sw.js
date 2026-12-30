// Guarda en el celular la pantalla de gastos para abrirla sin señal.
const CACHE = 'gastos-v1';
const PANTALLA = '{{ url_for("gastos.rapido") }}';
const ARCHIVOS = [PANTALLA, '{{ url_for("gastos.manifiesto") }}', '{{ url_for("gastos.icono") }}'];

self.addEventListener('install', e => { e.waitUntil(caches.open(CACHE).then(c => c.addAll(ARCHIVOS))); self.skipWaiting(); });
self.addEventListener('activate', e => e.waitUntil(clients.claim()));
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin) return;
  if (ARCHIVOS.includes(url.pathname)) {
    // Primero lo guardado (rápido aun con señal débil) y se actualiza por detrás
    e.respondWith(caches.open(CACHE).then(async c => {
      const guardado = await c.match(url.pathname);
      const red = fetch(e.request).then(r => { if (r.ok && !r.redirected) c.put(url.pathname, r.clone()); return r; });
      if (guardado) { e.waitUntil(red.catch(() => {})); return guardado; }
      return red;
    }));
  } else if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request).catch(() => caches.match(PANTALLA)));
  }
});
