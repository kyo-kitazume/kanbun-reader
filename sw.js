const SHELL_CACHE = "kanbun-shell-v4";
const MEDIA_CACHE = "kanbun-media-v1";

const SHELL_ASSETS = [
  "./",
  "./index.html",
  "./student.html",
  "./style.css",
  "./app.js",
  "./manifest.webmanifest",
  "./manifest-student.webmanifest",
  "./icon.svg",
  "./icon-192.png",
  "./icon-512.png",
  "./episodes/index.json",
  "./episodes/data.js",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(SHELL_CACHE)
      .then((cache) => cache.addAll(SHELL_ASSETS))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((k) => k !== SHELL_CACHE && k !== MEDIA_CACHE)
            .map((k) => caches.delete(k))
        )
      )
      .then(() => self.clients.claim())
  );
});

/**
 * iOS Safari / Android Chrome の <audio> オフライン再生時の Range リクエスト (206 Partial Content) に対応。
 */
async function serveCachedRange(request, cachedResponse) {
  const rangeHeader = request.headers.get("range");
  if (!rangeHeader) return cachedResponse;

  const buf = await cachedResponse.arrayBuffer();
  const total = buf.byteLength;
  const match = /bytes=(\d*)-(\d*)/.exec(rangeHeader);
  if (!match) return cachedResponse;

  const start = match[1] ? parseInt(match[1], 10) : 0;
  const end = match[2] ? Math.min(parseInt(match[2], 10), total - 1) : total - 1;

  if (start > end || start >= total) {
    return new Response(null, {
      status: 416,
      headers: { "Content-Range": `bytes */${total}` },
    });
  }

  const sliced = buf.slice(start, end + 1);
  const contentType = cachedResponse.headers.get("Content-Type") || "audio/mp4";

  return new Response(sliced, {
    status: 206,
    statusText: "Partial Content",
    headers: {
      "Content-Type": contentType,
      "Content-Range": `bytes ${start}-${end}/${total}`,
      "Content-Length": String(sliced.byteLength),
      "Accept-Ranges": "bytes",
    },
  });
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET" && req.method !== "HEAD") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  const isAudio = /\.(m4a|mp3|wav)$/i.test(url.pathname);

  if (isAudio) {
    event.respondWith(
      (async () => {
        const cleanUrl = url.origin + url.pathname;
        const mediaCache = await caches.open(MEDIA_CACHE);
        const cached = await mediaCache.match(cleanUrl);

        if (cached) {
          if (req.method === "HEAD") {
            return new Response(null, {
              status: 200,
              headers: {
                "Content-Type": cached.headers.get("Content-Type") || "audio/mp4",
                "Accept-Ranges": "bytes",
              },
            });
          }
          return serveCachedRange(req, cached);
        }

        return fetch(req);
      })()
    );
    return;
  }

  event.respondWith(
    (async () => {
      try {
        const fresh = await fetch(req);
        if (fresh && fresh.ok && req.method === "GET") {
          const targetCache = url.pathname.includes("/episodes/") ? MEDIA_CACHE : SHELL_CACHE;
          const cache = await caches.open(targetCache);
          cache.put(req, fresh.clone()).catch(() => {});
        }
        return fresh;
      } catch (_) {
        const cached = (await caches.match(req)) || (await caches.match(url.origin + url.pathname));
        if (cached) return cached;
        if (req.mode === "navigate") {
          const fallbackPath = url.pathname.endsWith("/student.html") ? "./student.html" : "./index.html";
          const fallback = await caches.match(fallbackPath);
          if (fallback) return fallback;
        }
        throw new Error("Offline and not cached");
      }
    })()
  );
});
