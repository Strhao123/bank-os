/* 个人账本 PWA：只缓存静态资源，不缓存账本页面与 API */
const CACHE = 'ledger-static-v13';
const STATIC_ASSETS = [
  '/static/css/common.css',
  '/static/css/modules.css',
  '/static/css/accounts.css',
  '/static/css/lab.css',
  '/static/css/settings.css',
  '/static/js/common.js',
  '/static/js/modules.js',
  '/static/js/transactions.js',
  '/static/js/accounts.js',
  '/static/js/lab.js',
  '/static/js/settings.js',
  '/static/js/sbti-art.js',
  '/static/offline.html',
  '/static/icons/icon-192.png',
  '/static/icons/icon-512.png',
  '/manifest.webmanifest'
];

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE).then(cache =>
      Promise.allSettled(STATIC_ASSETS.map(url => cache.add(url)))
    ).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  // 账本页面与 API 永不缓存，避免锁定后泄露数据
  if (url.pathname.startsWith('/api/')) return;

  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request).catch(() => caches.match('/static/offline.html'))
    );
    return;
  }

  if (url.pathname.startsWith('/static/')) {
    // 网络优先：本地开发时改完文件刷新即可生效，离线再回退到缓存
    event.respondWith(
      fetch(request).then(resp => {
        if (resp && resp.ok) {
          const copy = resp.clone();
          caches.open(CACHE).then(cache => cache.put(request, copy));
        }
        return resp;
      }).catch(() => caches.match(request).then(cached => cached || Response.error()))
    );
  }
});
