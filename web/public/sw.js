const CACHE = "safebasket-1";
const ASSET_LIMIT = 40;

async function keep(key, response) {
  if (!response.ok) return response;
  const cache = await caches.open(CACHE);
  await cache.put(key, response.clone());
  const assets = (await cache.keys()).filter((item) => new URL(item.url).pathname.startsWith("/assets/"));
  await Promise.all(assets.slice(0, -ASSET_LIMIT).map((item) => cache.delete(item)));
  return response;
}

const cacheFirst = async (request) =>
  (await caches.match(request)) ?? keep(request, await fetch(request));

const networkFirst = async (request, key) => {
  try {
    return await keep(key, await fetch(request));
  } catch (error) {
    const saved = await caches.match(key);
    if (saved) return saved;
    throw error;
  }
};

addEventListener("install", () => skipWaiting());
addEventListener("activate", (event) => event.waitUntil(clients.claim()));
addEventListener("fetch", (event) => {
  const { request } = event;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== location.origin) return;
  if (request.mode === "navigate") event.respondWith(networkFirst(request, "/"));
  else if (url.pathname.startsWith("/assets/")) event.respondWith(cacheFirst(request));
  else event.respondWith(networkFirst(request, url.pathname));
});
