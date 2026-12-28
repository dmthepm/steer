const SHELL_CACHE = "steer-shell-v13";
const MEDIA_CACHE = "steer-media-v1";
const NAV_CACHE = "steer-nav-v1";
const MEDIA_WAIT_MS = 3000;
const MAX_MEDIA_CACHE_ENTRIES = 30;
const NAV_KEY = "/__pending_nav__";
const OUTAGE_PAGE_KEY = "/__outage_page__";
const OUTAGE_TAG = "steer-watchdog-";
const OUTAGE_OPEN = "/?outage=1"; // an outage alert opens this; answered below, without the network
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
// The served HTML stamps every stylesheet, script, the shared core and /config.js with ?v=<the first 16 hex
// of the body's SHA-256>, so a stamped URL is one exact body. The worker checks that hash itself before it
// keeps a body under a stamp, and "/" is written last, only once every file it names is held: the stored
// shell is published whole or not at all, and always loads exactly the files it was built with.
const STAMPED_PATH = "(?:static\\/(?:css|js)\\/[A-Za-z0-9_.-]+|shared\\/steer_core\\.js|config\\.js)\\?v=[0-9a-f]{16}";
const STAMPED_ASSET_RE = new RegExp(`^\\/${STAMPED_PATH}$`);
const STAMPED_REF_RE = new RegExp(`\\b(?:src|href)="(\\/${STAMPED_PATH})"`, "g");
const STAMPED_CONFIG_PREFIX = "/config.js?v=";

function fastShellKey(url) {
  if (url.pathname === "/") return "/";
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

// Body identity: a response is kept under a stamp only when its bytes hash to that stamp. A server that
// answers an out-of-date stamp with its current file (a deploy between the HTML and this request) can
// therefore never plant that file under the old name.
async function bodyMatchesStamp(res, key) {
  try {
    const want = key.slice(key.indexOf("?v=") + 3);
    const digest = await self.crypto.subtle.digest("SHA-256", await res.clone().arrayBuffer());
    let hex = "";
    for (const b of new Uint8Array(digest).subarray(0, 8)) hex += b.toString(16).padStart(2, "0");
    return hex === want;
  } catch (_) {
    return false;
  }
}

// True once the body is held under its stamp: a storable 200 whose bytes the stamp names, written without losing a purge race.
async function storeVerified(key, res, reqGen) {
  return isCacheableResponse(res) && (await bodyMatchesStamp(res, key)) && (await safeCachePut(SHELL_CACHE, key, res, reqGen));
}

// A page asked for a stamp the server no longer has: the shell it runs is out of date. A complete shell
// is stored at once, so there is one coherent release for that page to land on.
let shellStale = false;
// Cache first; the network only answers a file this device has never stored, and only with the whole body
// the stamp names. A deploy can land between a page's HTML and its files, and the server then answers the
// old stamp with its current file: that answer is refused (a script that never runs cannot mix two
// releases), and so is any other success that is not that whole body (a 206, a redirect, an opaque answer).
// The current shell is then stored whole and the page is told; whether it reloads is the page's decision
// (noteStaleShell, api.js). A network answer for "/" is never stored from here: only refreshShell()
// publishes a shell, after it has checked every file.
function respondFromShell(e, req, key, reqGen) {
  let filled = null;
  let refused = false;
  const answered = (async () => {
    const hit = await shellCacheMatch(key);
    if (hit) return hit;
    const res = await fetch(req);
    if (res && res.status === 401) {
      await purgeAllOfflineCaches(true);
      return res;
    }
    // "/" is not a stamped file, and an error the page can read carries nothing for it to run.
    if (key === "/" || (res && res.status >= 400)) return res;
    if (!isCacheableResponse(res) || !(await bodyMatchesStamp(res, key))) {
      refused = shellStale = true;
      return new Response("", { status: 409, statusText: "Stale shell file", headers: { "Cache-Control": "no-store" } });
    }
    filled = safeCachePut(SHELL_CACHE, key, res.clone(), reqGen);
    return res;
  })();
  e.respondWith(answered);
  // Each open checks for a newer shell after it has answered, never before. A check that was already
  // running may have read the HTML before a deploy landed: if it gives up while a page is known to be
  // out of date, look once more.
  e.waitUntil(answered.then(() => filled, () => null).then(async () => {
    if (key !== "/" && !shellStale) return;
    let outcome = await refreshShell();
    if (shellStale && outcome === "incomplete") outcome = await refreshShell();
    if (refused && isWholeShell(outcome)) await tellPageShellIsStale(e.clientId);
  }));
}

// A check that ended with the server's current shell stored whole.
function isWholeShell(outcome) {
  return outcome === "updated" || outcome === "current";
}

// The worker never moves a page: it names the whole shell it now holds, and the page reloads onto it only
// if it is at rest and has not already spent this return's one automatic reload.
async function tellPageShellIsStale(clientId) {
  try {
    const client = clientId ? await self.clients.get(clientId) : null;
    if (client) client.postMessage({ type: "steer-shell-stale", shell: await storedShellRev() });
  } catch (_) {}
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
  // A shell that does not name its boot config by content cannot be published whole.
  if (![...wanted].some(key => key.startsWith(STAMPED_CONFIG_PREFIX))) return "incomplete";
  const cache = await caches.open(SHELL_CACHE);
  const held = await cache.match("/");
  const heldHtml = held ? await held.text() : null;

  // Every file the fetched shell names (stylesheets, scripts, the core, the boot config) is fetched,
  // checked against its stamp and stored before the shell itself. A 401 on any of them is a lapsed
  // sign-in like any other: everything is dropped and the pages are told. Any other miss (network
  // error, wrong bytes, failed write) leaves the shell this device already holds untouched.
  const outcomes = await Promise.all([...wanted].map(async key => {
    try {
      if (await cache.match(key)) return "stored";
      const assetRes = await fetch(key, { credentials: "same-origin" });
      if (assetRes && assetRes.status === 401) return "unauthorized";
      return (await storeVerified(key, assetRes, reqGen)) ? "stored" : "failed";
    } catch (_) {
      return "failed";
    }
  }));
  if (outcomes.includes("unauthorized")) {
    await purgeAllOfflineCaches(true);
    return "unauthorized";
  }
  if (outcomes.some(outcome => outcome !== "stored") || authGeneration !== reqGen) return "incomplete";

  const changed = heldHtml !== html;
  if (changed && !(await safeCachePut(SHELL_CACHE, "/", res, reqGen))) return "incomplete";
  // Drop stamped files that neither the open page's shell nor the stored one names.
  const keep = new Set([...wanted, ...stampedAssetKeys(heldHtml)]);
  for (const cached of await cache.keys()) {
    const u = new URL(cached.url);
    const key = u.pathname + u.search;
    if (STAMPED_ASSET_RE.test(key) && !keep.has(key)) await cache.delete(cached);
  }
  shellStale = false;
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

  if (pathname + url.search === OUTAGE_OPEN && req.mode === "navigate") {
    // Signed out, or no page yet: Steer itself.
    e.respondWith(savedOutagePage().then(page => (page ? outageStep(page) : Response.redirect(new URL("/", self.location.origin).href, 302))));
    return;
  }

  const fastKey = fastShellKey(url);
  if (fastKey) {
    respondFromShell(e, req, fastKey, reqGen);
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
    // Network first, for MEDIA_WAIT_MS: a revised card can reuse a picture's URL. Then the copy on this device shows
    // while the network goes on and refreshes it for next time. With no copy there is only the network to wait for.
    const live = (async () => {
      const res = await fetch(req);
      if (res && res.status === 401) {
        await purgeAllOfflineCaches(true);
      } else if (isCacheableResponse(res)) {
        await safeCachePut(MEDIA_CACHE, req, res.clone(), reqGen, { boundedMedia: true });
      }
      return res;
    })();
    e.waitUntil(live.catch(() => {}));
    e.respondWith((async () => {
      let timer;
      const slow = new Promise(resolve => { timer = setTimeout(resolve, MEDIA_WAIT_MS, null); });
      let failed = null;
      const res = await Promise.race([live.catch(err => { failed = err; return null; }), slow]);
      clearTimeout(timer);
      if (res) return res;
      const hit = await heldMedia(req);
      if (hit) return hit;
      if (failed) throw failed;
      return live;
    })());
  }
});

async function heldMedia(req) {
  await activePurgePromise;
  if (!("caches" in self)) return null;
  try {
    return (await (await caches.open(MEDIA_CACHE)).match(req)) || null;
  } catch (_) {
    return null;
  }
}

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

/** The page for an outage alert, saved by the signed-in app. Never taken from the alert itself, and "" when a purge
 *  starts at any point before the answer. */
async function savedOutagePage() {
  const reqGen = authGeneration; // before the first wait
  try {
    await activePurgePromise;
    const res = await (await caches.open(NAV_CACHE)).match(OUTAGE_PAGE_KEY);
    const url = new URL(res ? (await res.json()).url : "");
    if (authGeneration !== reqGen) return "";
    return url.protocol === "https:" && /^[a-z0-9.-]+$/.test(url.hostname) && /^\/s\/[A-Za-z0-9_-]{43}$/.test(url.pathname) && !url.search && !url.hash && !url.username && !url.password ? url.href : "";
  } catch (_) {
    return "";
  }
}

/** Steer's own step to the outage page: it moves on by itself, and offers both ways if the phone does not. */
function outageStep(url) {
  return new Response(`<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="1;url=${url}"><title>What happened?</title>
<style>:root{color-scheme:light dark}body{font:17px/1.5 system-ui,sans-serif;max-width:32rem;margin:0 auto;padding:3rem 1.25rem}a{display:block;padding:.75rem 0}</style></head>
<body><h1>Opening the outage page</h1><a href="${url}">See what happened</a><a href="/">Open Steer</a></body></html>`, {
    headers: {
      "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    },
  });
}

self.addEventListener("notificationclick", e => {
  e.notification.close();
  if (String(e.notification.tag || "").startsWith(OUTAGE_TAG)) {
    // Never openWindow() the outage page itself: another site's page answers null whether or not it opened. This
    // address is Steer's own, so null or an error means nothing opened, and Steer's offline view opens instead.
    e.waitUntil(savedOutagePage()
      .then(url => (url ? self.clients.openWindow(OUTAGE_OPEN) : null))
      .catch(() => null)
      .then(client => client || self.clients.openWindow("/")));
    return;
  }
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
  // page about to reload onto a newer shell (D455) asks too, with a port: it is told which shell this check
  // stored whole, or "" when the check did not finish. A shell held from before is never reported as current.
  if (e.data.type === "STEER_WARM_SHELL") {
    const port = e.ports && e.ports[0];
    e.waitUntil(refreshShell().then(async outcome => {
      if (port) port.postMessage({ shell: isWholeShell(outcome) ? await storedShellRev() : "" });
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
