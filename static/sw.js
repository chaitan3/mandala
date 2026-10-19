
const CACHE = 'lutris-library-v4';
const CORE = ['/', '/manifest.json'];

self.addEventListener('install', e => {
    e.waitUntil(caches.open(CACHE).then(c => c.addAll(CORE)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', e => {
    e.waitUntil(caches.keys().then(keys => Promise.all(
        keys.filter(k => k !== CACHE).map(k => caches.delete(k))
    )).then(() => self.clients.claim()));
});

self.addEventListener('fetch', e => {
    const req = e.request;
    if (req.method !== 'GET') return;

    // API and asset requests: network-first with cache fallback
    if (req.url.includes('/api/') || req.url.includes('/assets/')) {
        e.respondWith(
            fetch(req).then(res => {
                if (res.ok && !res.redirected) {
                    const copy = res.clone();
                    caches.open(CACHE).then(c => c.put(req, copy));
                }
                return res;
            }).catch(() => caches.match(req).then(m => m || Response.error()))
        );
        return;
    }

    // Navigation (page load): network-first with cache fallback,
    // so the latest HTML is always shown when online.
    if (req.mode === 'navigate') {
        e.respondWith(
            fetch(req).then(res => {
                if (res.ok && !res.redirected) {
                    const copy = res.clone();
                    caches.open(CACHE).then(c => c.put(req, copy));
                }
                return res;
            }).catch(() => caches.match(req).then(m => m || caches.match('/')))
        );
        return;
    }

    // App shell: cache-first, then network
    e.respondWith(
        caches.match(req).then(cached => cached ||
            fetch(req).then(res => {
                if (res.ok && !res.redirected) {
                    const copy = res.clone();
                    caches.open(CACHE).then(c => c.put(req, copy));
                }
                return res;
            }))
    );
});
