const CACHE_NAME = "homecycle-static-v6";
const OFFLINE_URL = "/offline/";
const PRECACHE_URLS = [
    OFFLINE_URL,
    "/static/households/app.css",
    "/static/households/app.js",
    "/static/households/theme.js",
    "/static/households/fonts/instrument-sans-latin-wght.woff2",
    "/static/households/fonts/instrument-sans-latin-ext-wght.woff2",
    "/static/households/icon.svg",
    "/static/households/icon-192.png",
    "/static/households/icon-512.png",
    "/static/households/icon-512-maskable.png",
    "/static/households/apple-touch-icon.png",
    "/static/households/manifest.json",
];
const PRECACHE_REQUESTS = PRECACHE_URLS.map(
    (url) => new Request(url, { credentials: "omit" })
);

self.addEventListener("install", (event) => {
    event.waitUntil(
        caches
            .open(CACHE_NAME)
            .then((cache) => cache.addAll(PRECACHE_REQUESTS))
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
                        .filter((key) => key !== CACHE_NAME)
                        .map((key) => caches.delete(key))
                )
            )
            .then(() => self.clients.claim())
    );
});

self.addEventListener("fetch", (event) => {
    const request = event.request;
    if (request.method !== "GET") {
        return;
    }
    const url = new URL(request.url);
    if (url.origin !== self.location.origin) {
        return;
    }
    if (request.mode === "navigate") {
        event.respondWith(
            fetch(request).catch(() =>
                caches.match(OFFLINE_URL).then(
                    (cached) =>
                        cached ||
                        new Response("You are offline.", {
                            status: 503,
                            statusText: "Service Unavailable",
                            headers: {
                                "Content-Type": "text/plain; charset=utf-8",
                            },
                        })
                )
            )
        );
        return;
    }
    if (url.pathname.startsWith("/static/")) {
        event.respondWith(
            fetch(request)
                .then((response) => {
                    if (response && response.ok) {
                        const copy = response.clone();
                        event.waitUntil(
                            caches
                                .open(CACHE_NAME)
                                .then((cache) => cache.put(request, copy))
                        );
                    }
                    return response;
                })
                .catch(() =>
                    caches.match(request).then(
                        (cached) =>
                            cached ||
                            new Response("Asset unavailable offline.", {
                                status: 503,
                                statusText: "Service Unavailable",
                                headers: {
                                    "Content-Type": "text/plain; charset=utf-8",
                                },
                            })
                    )
                )
        );
    }
});
