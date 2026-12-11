const SHELL_CACHE = "steer-shell-v13";
const MEDIA_CACHE = "steer-media-v1";
const NAV_CACHE = "steer-nav-v1";
const MAX_MEDIA_CACHE_ENTRIES = 30;
const NAV_KEY = "/__pending_nav__";
const CARD_CODE_RE = /^[A-Z]{1,3}[1-9][0-9]{0,4}$/;
const KEEP_CACHES = new Set([SHELL_CACHE, MEDIA_CACHE, NAV_CACHE]);

// Monotonic auth-generation fence: incremented synchronously on every 401 or explicit purge
// so delayed pre-revocation 200 responses can NEVER repopulate Cache Storage after a purge.
let authGeneration = 0;
let activePurgePromise = Promise.resolve();

function isCacheableShellPath(pathname) {
  return (
    pathname === "/" ||
    pathname.startsWith("/static/") ||
    pathname === "/shared/steer_core.js" ||
    pathname === "/manifest.webmanifest" ||
    pathname === "/icon.svg" ||
    pathname === "/icon-active" ||
    pathname === "/apple-touch-icon.png" ||
    pathname === "/apple-touch-icon-precomposed.png" ||
    pathname === "/icon-180.png" ||
    pathname === "/icon-512.png" ||
    pathname === "/favicon.ico" ||
    pathname === "/avatar.jpg"
  );
}

// D441: the shell opens from Cache Storage with no network in front of first paint.
// The served HTML stamps every stylesheet, script and the shared core with ?v=<content hash>, so a
// stamped URL is one exact body: it is answered from the cache for good, and the cached HTML always
// loads exactly the files it was built with. Each launch then fetches the HTML in the background;
// a changed shell is stored only once every file it names is cached, and takes over on the next open.
const STAMPED_ASSET_RE = /^\/(?:static\/(?:css|js)\/[A-Za-z0-9_.-]+|shared\/steer_core\.js)\?v=[0-9a-f]{8,64}$/;
const STAMPED_REF_RE = /\b(?:src|href)="(\/(?:static\/(?:css|js)\/[A-Za-z0-9_.-]+|shared\/steer_core\.js)\?v=[0-9a-f]{8,64})"/g;
const BOOT_CONFIG_PATH = "/config.js";

function fastShellKey(url) {
  if (url.pathname === "/" || url.pathname === BOOT_CONFIG_PATH) return url.pathname;
  const stamped = url.pathname + url.search;
  return STAMPED_ASSET_RE.test(stamped) ? stamped : "";
}

function stampedAssetKeys(html) {
  const keys = new Set();
  for (const m of String(html || "").matchAll(STAMPED_REF_RE)) keys.add(m[1]);
  return keys;
}

async function _deleteAllSteerCaches() {
  if ("caches" in self && typeof caches.keys === "function") {
    try {
      const names = await caches.keys();
      await Promise.all(names.map(name => (name.startsWith("steer-") ? caches.delete(name) : Promise.resolve())));
    } catch (_) {}
  }
}

async function _notifyClientsAuthRevoked() {
  if (self.clients && typeof self.clients.matchAll === "function") {
    try {
      const list = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
      for (const client of list) {
        try { client.postMessage({ type: "steer-auth-revoked" }); } catch (_) {}
      }
    } catch (_) {}
  }
}

function purgeAllOfflineCaches(notifyClients = false) {
  authGeneration += 1;
  const run = async () => {
    await _deleteAllSteerCaches();
    if (notifyClients) {
      await _notifyClientsAuthRevoked();
    }
  };
  activePurgePromise = activePurgePromise.then(run, run);
  return activePurgePromise;
}

async function safeCachePut(cacheName, cacheKey, res, reqGen, { boundedMedia = false } = {}) {
  if (!("caches" in self)) return false;
  if (authGeneration !== reqGen) return false;
  await activePurgePromise;
  if (authGeneration !== reqGen) return false;
  try {
    const cache = await caches.open(cacheName);
    if (authGeneration !== reqGen) return false;
    await cache.put(cacheKey, res);
    if (boundedMedia && typeof cache.keys === "function") {
      const keys = await cache.keys();
      while (keys.length > MAX_MEDIA_CACHE_ENTRIES) {
        const oldest = keys.shift();
        if (oldest) await cache.delete(oldest);
      }
    }
    // Re-check after cache.put: if a 401/purge raced during the write, re-purge immediately!
    if (authGeneration !== reqGen) {
      await _deleteAllSteerCaches();
      return false;
    }
    return true;
  } catch (_) {
    return false;
  }
}

function isCacheableResponse(res) {
  return Boolean(res && res.ok && res.status === 200 && (res.type === "basic" || res.type === "default"));
}

async function shellCacheMatch(key) {
  await activePurgePromise;
  if (!("caches" in self)) return null;
  try {
    const cache = await caches.open(SHELL_CACHE);
    return (await cache.match(key)) || null;
  } catch (_) {
    return null;
  }
}

// Cache first; the network only answers a file this device has never stored.
async function serveShellFast(req, key, reqGen) {
  const hit = await shellCacheMatch(key);
  if (hit) return hit;
  const res = await fetch(req);
  if (res && res.status === 401) {
    await purgeAllOfflineCaches(true);
    return res;
  }
  if (isCacheableResponse(res)) {
    await safeCachePut(SHELL_CACHE, key, res.clone(), reqGen);
  }
  return res;
}

// The name (<html data-shell>, D455) of the shell this worker would answer "/" with, or "".
async function storedShellRev() {
  try {
    const held = await shellCacheMatch("/");
    const found = held ? /<html[^>]* data-shell="([0-9a-f]{16})"/.exec(await held.text()) : null;
    return found ? found[1] : "";
  } catch (_) {
    return "";
  }
}

let shellRefreshPromise = null;

async function _refreshShellOnce() {
  if (!("caches" in self)) return "unsupported";
  await activePurgePromise;
  const reqGen = authGeneration;
  const res = await fetch("/", { credentials: "same-origin", cache: "no-store" });
  if (res && res.status === 401) {
    await purgeAllOfflineCaches(true);
    return "unauthorized";
  }
  if (!isCacheableResponse(res)) return "skipped";
  const html = await res.clone().text();
  const wanted = stampedAssetKeys(html);
  const cache = await caches.open(SHELL_CACHE);
  const held = await cache.match("/");
  const heldHtml = held ? await held.text() : null;

  // Every file the fetched shell names is stored before the shell itself; if one is missing, the
  // shell this device already holds stays whole and the next launch tries again.
  const stored = await Promise.all([...wanted].map(async key => {
    if (await cache.match(key)) return true;
    const assetRes = await fetch(key, { credentials: "same-origin" });
    if (assetRes && assetRes.status === 401) {
      await purgeAllOfflineCaches(true);
      return false;
    }
    return isCacheableResponse(assetRes) && safeCachePut(SHELL_CACHE, key, assetRes, reqGen);
  }));
  if (stored.includes(false) || authGeneration !== reqGen) return "incomplete";

  try {
    const cfgRes = await fetch(BOOT_CONFIG_PATH, { credentials: "same-origin", cache: "no-store" });
    if (isCacheableResponse(cfgRes)) await safeCachePut(SHELL_CACHE, BOOT_CONFIG_PATH, cfgRes, reqGen);
  } catch (_) {}

  const changed = heldHtml !== html;
  if (changed && !(await safeCachePut(SHELL_CACHE, "/", res, reqGen))) return "incomplete";
  // Drop stamped files that neither the open page's shell nor the stored one names.
  const keep = new Set([...wanted, ...stampedAssetKeys(heldHtml)]);
  for (const cached of await cache.keys()) {
    const u = new URL(cached.url);
    const key = u.pathname + u.search;
    if (STAMPED_ASSET_RE.test(key) && !keep.has(key)) await cache.delete(cached);
  }
  return changed ? "updated" : "current";
}

function refreshShell() {
  if (!shellRefreshPromise) {
    shellRefreshPromise = _refreshShellOnce().catch(() => "failed").finally(() => { shellRefreshPromise = null; });
  }
  return shellRefreshPromise;
}

self.addEventListener("install", () => self.skipWaiting());

self.addEventListener("activate", e => {
  e.waitUntil((async () => {
    if ("caches" in self && typeof caches.keys === "function") {
      try {
        const names = await caches.keys();
        await Promise.all(
          names.map(name => (name.startsWith("steer-") && !KEEP_CACHES.has(name) ? caches.delete(name) : Promise.resolve()))
        );
      } catch (_) {}
    }
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", e => {
  const req = e.request;
  if (!req || req.method !== "GET") return;
  let url;
  try {
    url = new URL(req.url, self.location.origin);
  } catch (_) {
    return;
  }
  if (url.origin !== self.location.origin) return;

  const pathname = url.pathname;
  const reqGen = authGeneration;

  // NEVER cache /api/* in Service Worker Cache Storage; only observe 401 to purge offline caches.
  if (pathname.startsWith("/api/")) {
    e.respondWith((async () => {
      const res = await fetch(req);
      if (res && res.status === 401) {
        await purgeAllOfflineCaches(true);
      }
      return res;
    })());
    return;
  }

  const fastKey = fastShellKey(url);
  if (fastKey) {
    e.respondWith(serveShellFast(req, fastKey, reqGen));
    // Each open checks for a newer shell after it has answered, never before.
    if (fastKey === "/") e.waitUntil(refreshShell());
    return;
  }

  if (isCacheableShellPath(pathname)) {
    const cacheKey = pathname === "/" ? "/" : pathname;
    e.respondWith((async () => {
      try {
        const res = await fetch(req);
        if (res && res.status === 401) {
          await purgeAllOfflineCaches(true);
          return res;
        }
        if (isCacheableResponse(res)) {
          await safeCachePut(SHELL_CACHE, cacheKey, res.clone(), reqGen);
        }
        return res;
      } catch (err) {
        await activePurgePromise;
        if ("caches" in self) {
          const cache = await caches.open(SHELL_CACHE);
          const hit = await cache.match(cacheKey);
          if (hit) return hit;
        }
        throw err;
      }
    })());
    return;
  }

  if (pathname.startsWith("/media/")) {
    e.respondWith((async () => {
      try {
        const res = await fetch(req);
        if (res && res.status === 401) {
          await purgeAllOfflineCaches(true);
          return res;
        }
        if (isCacheableResponse(res)) {
          await safeCachePut(MEDIA_CACHE, req, res.clone(), reqGen, { boundedMedia: true });
        }
        return res;
      } catch (err) {
        await activePurgePromise;
        if ("caches" in self) {
          const cache = await caches.open(MEDIA_CACHE);
          const hit = await cache.match(req);
          if (hit) return hit;
        }
        throw err;
      }
    })());
  }
});

self.addEventListener("push", e => {
  let data = { title: "Steer", body: "New decision ready", url: "/" };
  try {
    if (e.data) data = Object.assign(data, e.data.json());
  } catch (_) {
    if (e.data) data.body = e.data.text();
  }
  e.waitUntil(
    self.registration.showNotification(data.title || "Steer", {
      body: data.body || "",
      icon: "/apple-touch-icon.png",
      badge: "/apple-touch-icon.png",
      tag: data.code || "steer",
      data: { url: data.url || "/" },
    })
  );
});

self.addEventListener("notificationclick", e => {
  e.notification.close();
  const rawUrl = (e.notification.data && e.notification.data.url) || "/";
  let code = "";
  let safeUrl = "/";
  try {
    const parsed = new URL(rawUrl, self.location.origin);
    if (parsed.origin === self.location.origin) {
      const cand = (parsed.searchParams.get("card") || "").trim().toUpperCase();
      if (CARD_CODE_RE.test(cand)) {
        code = cand;
        safeUrl = `/?card=${encodeURIComponent(code)}`;
      }
    }
  } catch (_) {}
  e.waitUntil((async () => {
    // Persist pending notification target so backgrounded/reloading iOS PWAs always route to it over persisted views
    if (code && "caches" in self) {
      try {
        const cache = await caches.open(NAV_CACHE);
        await cache.put(
          NAV_KEY,
          new Response(JSON.stringify({ code, url: safeUrl, at: Date.now() }), {
            headers: { "Content-Type": "application/json", "Cache-Control": "no-store" },
          })
        );
      } catch (_) {}
    }
    const list = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    const preferred = list.find(c => c.visibilityState === "visible" && "focus" in c) || list.find(c => "focus" in c);
    if (preferred) {
      try { await preferred.focus(); } catch (_) {}
      if (code) {
        preferred.postMessage({ type: "focus-card", code, url: safeUrl });
      } else if ("navigate" in preferred) {
        try { await preferred.navigate(safeUrl); } catch (_) {}
      }
      return;
    }
    if (self.clients.openWindow) {
      return self.clients.openWindow(safeUrl);
    }
  })());
});

// Separate compatibility check: clear already-shown notification on actual card read when supported,
// and purge all offline caches on explicit auth-revocation/logout signal.
self.addEventListener("message", e => {
  if (!e.data) return;
  if (e.data.type === "STEER_CLEAR_OFFLINE_CACHES") {
    e.waitUntil(purgeAllOfflineCaches(false));
    return;
  }
  // A page this worker did not serve (first install) asks for the shell to be stored for its next open. A
  // page about to reload onto a newer shell (D455) asks too, with a port: it is told which shell is held now.
  if (e.data.type === "STEER_WARM_SHELL") {
    const port = e.ports && e.ports[0];
    e.waitUntil(refreshShell().then(async () => {
      if (port) port.postMessage({ shell: await storedShellRev() });
    }));
    return;
  }
  if (e.data.type !== "clear-notification") return;
  const code = String(e.data.code || "").trim().toUpperCase();
  if (!CARD_CODE_RE.test(code)) return;
  if (!self.registration || typeof self.registration.getNotifications !== "function") return;
  e.waitUntil((async () => {
    try {
      const shown = await self.registration.getNotifications({ tag: code });
      for (const n of shown) n.close();
    } catch (_) {}
  })());
});
