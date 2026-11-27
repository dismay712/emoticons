/* Copy this file to your blog origin, normally /artalk-bilibili-sw.js.
 * If the site already has a worker, merge fetchBilibiliImage and its fetch
 * branch into that worker instead of registering this as a second worker.
 */

function fetchBilibiliImage(request) {
  if (request.method !== 'GET' || request.destination !== 'image') return null;
  const url = new URL(request.url);
  if (
    url.protocol !== 'https:' ||
    !url.hostname.endsWith('.hdslb.com') ||
    !/^\/bfs\/(emote|garb)\//.test(url.pathname)
  ) return null;

  // Keep the original CDN URL, request mode and opaque image response.
  return fetch(new Request(request, {
    referrer: '',
    referrerPolicy: 'no-referrer',
    credentials: 'omit',
  }));
}

self.addEventListener('install', (event) => {
  event.waitUntil(self.skipWaiting());
});

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener('fetch', (event) => {
  const response = fetchBilibiliImage(event.request);
  if (response) event.respondWith(response);
});
