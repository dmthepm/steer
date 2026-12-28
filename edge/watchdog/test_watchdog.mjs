// Outage watchdog Worker: auth, state machine, durable push queue, SSRF guard, RFC vectors, CPU budget.
// Run: node --test edge/watchdog/test_watchdog.mjs  (Node >= 22.13 for node:sqlite; no npm install)
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { fileURLToPath } from "node:url";

import {
  createWatchdog,
  LIMITS,
  pagePath,
  parseBeat,
  plainDuration,
  planBeat,
  PUSH_TTL,
  safeEqual,
  signMessage,
  tagFor,
  validatePushEndpoint,
} from "./worker.js";
import {
  MAX_PLAINTEXT_BYTES,
  b64uDecode,
  b64uEncode,
  buildPushRequest,
  buildVapidJwt,
  concatBytes,
  encryptRecord,
  encryptWebPush,
  hkdf,
  importVapidKeys,
  topicForTag,
} from "./webpush_cf.js";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SCHEMA = fs.readFileSync(path.join(HERE, "schema.sql"), "utf8");
const ENC = new TextEncoder();
const DEC = new TextDecoder();
const SECRET = "hb-test-secret-0123456789abcdefghijklmnop";
const ADMIN = "admin-test-token-0123456789abcdefghijklmno";
const HOST = "home";
const T0 = 1_900_000_000; // Unix seconds

// ---------------------------------------------------------------------------------------------
// Fake D1 over real SQLite, so the shipped schema.sql and every SQL statement run for real.

class FakeStmt {
  constructor(db, sql, args) {
    this.db = db;
    this.sql = sql;
    this.args = args;
  }
  bind(...args) {
    return new FakeStmt(this.db, this.sql, args);
  }
  _exec() {
    const st = this.db.sqlite.prepare(this.sql);
    if (/^\s*SELECT/i.test(this.sql)) return { success: true, results: st.all(...this.args).map(r => ({ ...r })), meta: { changes: 0 } };
    const r = st.run(...this.args);
    return { success: true, results: [], meta: { changes: Number(r.changes) } };
  }
  async first() {
    this.db._touch();
    const r = this.db.sqlite.prepare(this.sql).get(...this.args);
    return r ? { ...r } : null;
  }
  async all() {
    this.db._touch();
    return this._exec();
  }
  async run() {
    this.db._touch();
    return this._exec();
  }
}

class FakeD1 {
  constructor() {
    this.sqlite = new DatabaseSync(":memory:");
    this.sqlite.exec(SCHEMA);
    this.calls = 0;
    this.failWith = null;
    this.beforeBatch = null;
  }
  _touch() {
    this.calls++;
    if (this.failWith) throw new Error(this.failWith);
  }
  prepare(sql) {
    return new FakeStmt(this, sql, []);
  }
  async batch(stmts) {
    this._touch();
    if (this.beforeBatch) {
      const hook = this.beforeBatch;
      this.beforeBatch = null;
      hook(this);
    }
    this.sqlite.exec("BEGIN");
    try {
      const out = stmts.map(s => s._exec());
      this.sqlite.exec("COMMIT");
      return out;
    } catch (err) {
      this.sqlite.exec("ROLLBACK");
      throw err;
    }
  }
  q(sql, ...args) {
    return this.sqlite.prepare(sql).all(...args).map(r => ({ ...r }));
  }
}

// ---------------------------------------------------------------------------------------------
// Keys, subscriptions, and a fake push service that really decrypts what it receives.

async function makeVapid() {
  const kp = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, true, ["sign", "verify"]);
  const pkcs8 = new Uint8Array(await crypto.subtle.exportKey("pkcs8", kp.privateKey));
  const b64 = btoa(String.fromCharCode(...pkcs8)).match(/.{1,64}/g).join("\n");
  const pem = `-----BEGIN PRIVATE KEY-----\n${b64}\n-----END PRIVATE KEY-----\n`;
  const pub = new Uint8Array(await crypto.subtle.exportKey("raw", kp.publicKey));
  const jwk = await crypto.subtle.exportKey("jwk", kp.privateKey);
  return { pem, jwk, publicB64u: b64uEncode(pub), publicKey: kp.publicKey };
}

async function makeSubscriber(endpoint) {
  const kp = await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
  const pub = new Uint8Array(await crypto.subtle.exportKey("raw", kp.publicKey));
  const auth = crypto.getRandomValues(new Uint8Array(16));
  return { endpoint, p256dh: b64uEncode(pub), auth: b64uEncode(auth), privateKey: kp.privateKey, uaPublic: pub, authSecret: auth };
}

// RFC 8291 receiver side, used to prove the bytes on the wire decrypt to the intended payload.
async function decryptWebPush(body, sub) {
  const salt = body.subarray(0, 16);
  const idlen = body[20];
  const asPublic = body.subarray(21, 21 + idlen);
  const ct = body.subarray(21 + idlen);
  const asKey = await crypto.subtle.importKey("raw", asPublic, { name: "ECDH", namedCurve: "P-256" }, false, []);
  const ecdh = new Uint8Array(await crypto.subtle.deriveBits({ name: "ECDH", public: asKey }, sub.privateKey, 256));
  const ikm = await hkdf(sub.authSecret, ecdh, concatBytes(ENC.encode("WebPush: info\0"), sub.uaPublic, asPublic), 32);
  const cek = await hkdf(salt, ikm, ENC.encode("Content-Encoding: aes128gcm\0"), 16);
  const nonce = await hkdf(salt, ikm, ENC.encode("Content-Encoding: nonce\0"), 12);
  const key = await crypto.subtle.importKey("raw", cek, "AES-GCM", false, ["decrypt"]);
  const padded = new Uint8Array(await crypto.subtle.decrypt({ name: "AES-GCM", iv: nonce }, key, ct));
  assert.equal(padded[padded.length - 1], 2, "final record delimiter");
  return JSON.parse(DEC.decode(padded.subarray(0, -1)));
}

function makePushService() {
  const sent = [];
  const scripts = new Map(); // endpoint -> array of statuses (or {status, headers} / "throw")
  return {
    sent,
    script(endpoint, ...outcomes) {
      scripts.set(endpoint, outcomes);
    },
    async fetch(url, init) {
      sent.push({ url, init });
      const queue = scripts.get(url) || [];
      const next = queue.length ? queue.shift() : 201;
      if (next === "throw") throw new TypeError("network down");
      const spec = typeof next === "number" ? { status: next } : next;
      return new Response(spec.status === 201 ? null : "provider says no", { status: spec.status, headers: spec.headers || {} });
    },
  };
}

const ENDPOINTS = [
  "https://web.push.apple.com/QGz-phone-one",
  "https://fcm.googleapis.com/fcm/send/desktop-two",
  "https://updates.push.services.mozilla.com/wpush/v2/laptop-three",
  "https://wns2-par02p.notify.windows.com/w/?token=BQYAAAB-four",
];

async function setup({ subs = 2, env: envOverrides = {} } = {}) {
  const db = new FakeD1();
  const vapid = await makeVapid();
  const push = makePushService();
  const clock = { ms: T0 * 1000 };
  const env = {
    DB: db,
    WATCHDOG_HOST_ID: HOST,
    WATCHDOG_HEARTBEAT_SECRET: SECRET,
    WATCHDOG_ADMIN_TOKEN: ADMIN,
    VAPID_PRIVATE_KEY: vapid.pem,
    VAPID_PUBLIC_KEY: vapid.publicB64u,
    VAPID_SUBJECT: "mailto:ops@example.com",
    ...envOverrides,
  };
  const wd = createWatchdog({ now: () => clock.ms, fetchImpl: (u, i) => push.fetch(u, i) });
  const fingerprint = (await importVapidKeys({ privateKey: vapid.pem, subject: env.VAPID_SUBJECT })).fingerprint;
  const subscribers = [];
  for (const ep of ENDPOINTS.slice(0, subs)) subscribers.push(await makeSubscriber(ep));
  const h = {
    db, env, wd, push, clock, vapid, fingerprint, subscribers,
    now: () => Math.floor(clock.ms / 1000),
    advance(sec) {
      clock.ms += sec * 1000;
    },
    seq: 0,
    bootId: "boot-0000-aaaa",
    async beat(over = {}) {
      const seq = over.seq ?? ++h.seq;
      const msg = {
        host_id: over.host_id ?? HOST,
        boot_id: over.boot_id ?? h.bootId,
        seq,
        deck_ok: over.deck_ok ?? true,
        sent_at: over.sent_at ?? h.now(),
        nonce: over.nonce ?? b64uEncode(crypto.getRandomValues(new Uint8Array(18))),
      };
      const body = over.raw ?? JSON.stringify(msg);
      const sig = over.sig ?? (await signMessage(over.secret ?? SECRET, "POST\n/heartbeat\n", ENC.encode(body)));
      const headers = { "Content-Type": "application/json", "X-Watchdog-Signature": sig, ...(over.headers || {}) };
      const res = await wd.fetch(new Request("https://wd.example.workers.dev/heartbeat", { method: "POST", headers, body }), env);
      return { status: res.status, json: await res.json(), msg, body };
    },
    async admin(pathname, payload, token = ADMIN) {
      const res = await wd.fetch(
        new Request(`https://wd.example.workers.dev${pathname}`, {
          method: "POST",
          headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        }),
        env,
      );
      return { status: res.status, json: await res.json() };
    },
    async sync(list = subscribers, keyId = fingerprint) {
      return h.admin("/admin/subscriptions", {
        vapid_key_id: keyId,
        subscriptions: list.map(s => ({ endpoint: s.endpoint, p256dh: s.p256dh, auth: s.auth })),
      });
    },
    cron() {
      return wd.runCron(env);
    },
    host() {
      return db.q("SELECT * FROM hosts WHERE host_id = ?", HOST)[0];
    },
    pushes(where = "1=1") {
      return db.q(`SELECT * FROM pending_pushes WHERE ${where} ORDER BY created_at, push_id`);
    },
    async decrypted(sentItem) {
      const sub = subscribers.find(s => s.endpoint === sentItem.url);
      return decryptWebPush(sentItem.init.body, sub);
    },
  };
  if (subs) assert.equal((await h.sync()).status, 200);
  return h;
}

// ---------------------------------------------------------------------------------------------
// RFC test vectors

test("RFC 8188 section 3.1 aes128gcm vector", async () => {
  const out = await encryptRecord({
    ikm: b64uDecode("yqdlZ-tYemfogSmv7Ws5PQ"),
    salt: b64uDecode("I1BsxtFttlv3u_Oo94xnmw"),
    plaintext: ENC.encode("I am the walrus"),
  });
  assert.equal(b64uEncode(out), "I1BsxtFttlv3u_Oo94xnmwAAEAAA-NAVub2qFgBEuQKRapoZu-IxkIva3MEB1PD-ly8Thjg");
  // 21-byte header + 15 + 1 delimiter + 16 tag. (The RFC prose says 54 octets; its 71 base64url chars are 53.)
  assert.equal(out.length, 53);
});

test("RFC 8291 appendix A: intermediate values and final message", async () => {
  const asPublic = b64uDecode("BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8");
  const uaPublic = "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4";
  const auth = "BTBZMqHH6r4Tts7J_aSIgg";
  const alg = { name: "ECDH", namedCurve: "P-256" };
  const asJwk = { kty: "EC", crv: "P-256", d: "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw", x: b64uEncode(asPublic.subarray(1, 33)), y: b64uEncode(asPublic.subarray(33)) };
  const asKeyPair = {
    privateKey: await crypto.subtle.importKey("jwk", asJwk, alg, false, ["deriveBits"]),
    publicKey: await crypto.subtle.importKey("raw", asPublic, alg, true, []),
  };
  // Intermediate: ECDH secret and IKM.
  const uaKey = await crypto.subtle.importKey("raw", b64uDecode(uaPublic), alg, false, []);
  const ecdh = new Uint8Array(await crypto.subtle.deriveBits({ name: "ECDH", public: uaKey }, asKeyPair.privateKey, 256));
  assert.equal(b64uEncode(ecdh), "kyrL1jIIOHEzg3sM2ZWRHDRB62YACZhhSlknJ672kSs");
  const ikm = await hkdf(b64uDecode(auth), ecdh, concatBytes(ENC.encode("WebPush: info\0"), b64uDecode(uaPublic), asPublic), 32);
  assert.equal(b64uEncode(ikm), "S4lYMb_L0FxCeq0WhDx813KgSYqU26kOyzWUdsXYyrg");
  const salt = b64uDecode("DGv6ra1nlYgDCS1FRnbzlw");
  assert.equal(b64uEncode(await hkdf(salt, ikm, ENC.encode("Content-Encoding: aes128gcm\0"), 16)), "oIhVW04MRdy2XN9CiKLxTg");
  assert.equal(b64uEncode(await hkdf(salt, ikm, ENC.encode("Content-Encoding: nonce\0"), 12)), "4h_95klXJ5E_qnoN");
  // Final message, byte for byte.
  const out = await encryptWebPush(b64uDecode("V2hlbiBJIGdyb3cgdXAsIEkgd2FudCB0byBiZSBhIHdhdGVybWVsb24"), { p256dh: uaPublic, auth }, { salt, asKeyPair });
  assert.equal(
    b64uEncode(out),
    "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN",
  );
});

test("Web Push round trip: random ephemeral keys decrypt at the receiver; oversized payload refused", async () => {
  const sub = await makeSubscriber(ENDPOINTS[0]);
  const body = await encryptWebPush(ENC.encode(JSON.stringify({ title: "t", body: "b" })), sub);
  assert.deepEqual(await decryptWebPush(body, sub), { title: "t", body: "b" });
  await assert.rejects(encryptWebPush(new Uint8Array(MAX_PLAINTEXT_BYTES + 1), sub), /too large/);
  await assert.rejects(encryptWebPush(new Uint8Array(4), { p256dh: sub.p256dh, auth: "AAAA" }), /16 bytes/);
});

test("VAPID: PEM, JWK and raw-scalar keys agree; mismatched public key fails closed; JWT verifies", async () => {
  const v = await makeVapid();
  const subject = "mailto:ops@example.com";
  const fromPem = await importVapidKeys({ privateKey: v.pem, publicKey: v.publicB64u, subject });
  const fromJwk = await importVapidKeys({ privateKey: JSON.stringify(v.jwk), subject });
  const fromRaw = await importVapidKeys({ privateKey: v.jwk.d, publicKey: v.publicB64u, subject });
  assert.equal(fromPem.publicB64u, v.publicB64u);
  assert.equal(fromJwk.fingerprint, fromPem.fingerprint);
  assert.equal(fromRaw.fingerprint, fromPem.fingerprint);
  assert.match(fromPem.fingerprint, /^sha256:[0-9a-f]{16}$/);

  const other = await makeVapid();
  await assert.rejects(importVapidKeys({ privateKey: v.pem, publicKey: other.publicB64u, subject }), /does not match/);
  await assert.rejects(importVapidKeys({ privateKey: JSON.stringify({ ...v.jwk, x: other.jwk.x, y: other.jwk.y }), subject }), /not a valid|does not match/);
  await assert.rejects(importVapidKeys({ privateKey: v.pem, subject: "javascript:alert(1)" }), /subject/);
  await assert.rejects(importVapidKeys({ privateKey: "", subject }), /missing/);

  const jwt = await buildVapidJwt("https://web.push.apple.com", fromPem, T0);
  const [h, c, s] = jwt.split(".");
  const claims = JSON.parse(DEC.decode(b64uDecode(c)));
  assert.deepEqual(claims, { aud: "https://web.push.apple.com", exp: T0 + 12 * 3600, sub: subject });
  const ok = await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, v.publicKey, b64uDecode(s), ENC.encode(`${h}.${c}`));
  assert.ok(ok, "ES256 signature verifies with the advertised public key");
});

test("CPU budget: 4-recipient outage tick (cold VAPID import and warm) stays well under the 10 ms Free-plan limit", async t => {
  const v = await makeVapid();
  const subs = await Promise.all(ENDPOINTS.map(makeSubscriber)); // 4 distinct push services: 4 JWT signatures
  const payload = { title: "Your home computer went offline", body: "Nothing heard from it for 5 minutes. Please check its power and internet. Tap for details.", url: "/", code: tagFor(HOST, "0123456789abcdef") };
  const load = () => importVapidKeys({ privateKey: v.pem, publicKey: v.publicB64u, subject: "mailto:ops@example.com" });
  const warmVapid = await load();
  async function tick(vapid) {
    const jwtCache = new Map();
    const topic = await topicForTag(payload.code);
    for (const sub of subs) await buildPushRequest(sub, payload, vapid, { ttl: 300, urgency: "high", topic, nowSec: T0, jwtCache });
  }
  // process.cpuUsage() counts every thread (including the libuv pool Node runs WebCrypto on), so this
  // over-states what a Worker isolate is billed for; it is still the honest upper bound we can measure.
  async function measure(fn, n) {
    for (let i = 0; i < 20; i++) await fn();
    const cpu = [];
    for (let i = 0; i < n; i++) {
      const c0 = process.cpuUsage();
      await fn();
      const d = process.cpuUsage(c0);
      cpu.push((d.user + d.system) / 1000);
    }
    cpu.sort((a, b) => a - b);
    return { p50: cpu[Math.floor(n / 2)], p95: cpu[Math.floor(n * 0.95)] };
  }
  const cold = await measure(async () => tick(await load()), 150);
  const warm = await measure(() => tick(warmVapid), 150);
  const report =
    `4-recipient web push tick CPU: cold (VAPID import + 4 encrypt + 4 JWT) p50=${cold.p50.toFixed(2)}ms p95=${cold.p95.toFixed(2)}ms; ` +
    `warm (cached VAPID) p50=${warm.p50.toFixed(2)}ms p95=${warm.p95.toFixed(2)}ms; budget 10ms`;
  t.diagnostic(report);
  console.log(`# ${report}`);
  assert.ok(cold.p50 < 5, report);
  assert.ok(warm.p50 < 5, report);
  assert.ok(warm.p95 < 10, report);
});

// ---------------------------------------------------------------------------------------------
// Heartbeat authentication and ordering (everything rejected before D1 must not touch D1)

test("first verified beat arms the watchdog; fresh deploy never alerts before it", async () => {
  const h = await setup();
  h.advance(3600);
  await h.cron();
  assert.equal(h.host(), undefined, "no host row, no outage, before the first beat");
  assert.equal(h.pushes().length, 0);
  const r = await h.beat();
  assert.equal(r.status, 200);
  assert.deepEqual(r.json, { ok: true, state: "up", armed: true });
  const row = h.host();
  assert.equal(row.state, "up");
  assert.equal(row.last_seq, 1);
  assert.equal(row.last_beat_at, h.now());
});

test("pre-D1 rejection: bad signature, wrong secret, unknown host, oversized body, malformed JSON, bad syntax", async () => {
  const h = await setup();
  await h.beat();
  const before = h.db.calls;
  const cases = [
    [{ sig: "A".repeat(43) }, 401, "bad_sig"],
    [{ sig: "not-a-sig" }, 401, "bad_sig"],
    [{ secret: "x".repeat(40) }, 401, "bad_sig"],
    [{ host_id: "other-host" }, 403, "unknown_host"],
    [{ raw: "{" }, 400, "bad_json"],
    [{ raw: JSON.stringify({ host_id: HOST }) }, 400, "bad_request"],
    [{ raw: JSON.stringify({ host_id: HOST, boot_id: "boot-0000-aaaa", seq: 9, deck_ok: true, sent_at: T0, nonce: "x".repeat(20), extra: 1 }) }, 400, "bad_request"],
    [{ nonce: "short" }, 400, "bad_request"],
    [{ nonce: "has spaces in it, nope" }, 400, "bad_request"],
    [{ boot_id: "../../etc" }, 400, "bad_request"],
    [{ seq: 0 }, 400, "bad_request"],
    [{ seq: 1.5 }, 400, "bad_request"],
    [{ deck_ok: "yes" }, 400, "bad_request"],
    [{ sent_at: "1900000000" }, 400, "bad_request"],
    [{ raw: "x".repeat(LIMITS.heartbeatBytes + 1) }, 413, "too_large"],
    [{ raw: "{}", headers: { "Content-Length": String(LIMITS.heartbeatBytes + 1) } }, 413, "too_large"],
  ];
  for (const [over, status, code] of cases) {
    const r = await h.beat(over);
    assert.equal(r.status, status, JSON.stringify(over).slice(0, 80));
    assert.equal(r.json.error, code);
  }
  assert.equal(h.db.calls, before, "no rejected request reached D1");
  assert.equal(h.host().last_seq, 1);
  const get = await h.wd.fetch(new Request("https://wd.example.workers.dev/heartbeat"), h.env);
  assert.equal(get.status, 405);
});

test("clock skew is reported as 401 clock_skew (distinct from bad_sig) with server time, before D1", async () => {
  const h = await setup();
  const before = h.db.calls;
  for (const delta of [-91, 91, -3600]) {
    const r = await h.beat({ sent_at: h.now() + delta });
    assert.equal(r.status, 401);
    assert.deepEqual(r.json, { error: "clock_skew", server_time: h.now() });
  }
  assert.equal(h.db.calls, before);
  assert.equal((await h.beat({ sent_at: h.now() - 90 })).status, 200, "exactly 90s of skew is accepted");
});

test("replayed nonce and out-of-order seq are rejected atomically; nothing is half-applied", async () => {
  const h = await setup();
  const first = await h.beat({ seq: 5 });
  assert.equal(first.status, 200);
  // Exact replay of the accepted message.
  const res = await h.wd.fetch(
    new Request("https://wd.example.workers.dev/heartbeat", {
      method: "POST",
      headers: { "X-Watchdog-Signature": await signMessage(SECRET, "POST\n/heartbeat\n", ENC.encode(first.body)) },
      body: first.body,
    }),
    h.env,
  );
  assert.equal(res.status, 409);
  // Newer seq, reused nonce: the nonce insert fails and the whole batch (including the hosts update) rolls back.
  h.advance(10);
  const reused = await h.beat({ seq: 6, nonce: first.msg.nonce });
  assert.equal(reused.status, 409);
  assert.equal(reused.json.error, "replay");
  assert.equal(h.host().last_seq, 5);
  // Older or equal seq on the same boot.
  assert.equal((await h.beat({ seq: 4 })).json.error, "stale_seq");
  assert.equal((await h.beat({ seq: 5 })).json.error, "stale_seq");
  assert.equal((await h.beat({ seq: 6 })).status, 200);
  assert.equal(h.host().last_seq, 6);
});

test("authenticated reboot: new boot_id with seq=1 is accepted; the old session cannot come back", async () => {
  const h = await setup();
  for (let i = 0; i < 3; i++) {
    assert.equal((await h.beat()).status, 200);
    h.advance(60);
  }
  const reboot = await h.beat({ boot_id: "boot-1111-bbbb", seq: 1 });
  assert.equal(reboot.status, 200);
  assert.equal(reboot.json.reboot, true);
  assert.equal(h.host().boot_id, "boot-1111-bbbb");
  assert.equal(h.host().last_seq, 1);
  // A delayed beat from the previous boot (older sent_at) loses even with a higher seq.
  const stale = await h.beat({ boot_id: "boot-0000-aaaa", seq: 99, sent_at: h.now() - 30 });
  assert.equal(stale.status, 409);
  assert.equal(stale.json.error, "stale_seq");
  assert.equal((await h.beat({ boot_id: "boot-1111-bbbb", seq: 2 })).status, 200);
});

test("fresh retry nonces preserve one failed deck observation after a conflict or lost response", async () => {
  const h = await setup({ subs: 0 });
  const retryNonce = offset => `r${offset}_${b64uEncode(crypto.getRandomValues(new Uint8Array(18)))}`;
  await h.beat();
  h.advance(60);

  h.db.beforeBatch = db => db.sqlite.prepare("UPDATE hosts SET transition_id = 'other-writer'").run();
  const first = await h.beat({ deck_ok: false });
  assert.equal(first.status, 409);
  assert.equal(first.json.error, "conflict");
  assert.equal(h.db.q("SELECT nonce FROM nonces WHERE nonce = ?", first.msg.nonce).length, 1);
  assert.equal(h.host().deck_fail_beats, 0);

  h.advance(1);
  assert.equal((await h.beat({ deck_ok: false, nonce: retryNonce(1) })).status, 200);
  assert.equal(h.host().deck_fail_beats, 1);
  const failedSince = h.host().deck_fail_since;

  h.advance(3);
  assert.equal((await h.beat({ deck_ok: false, nonce: retryNonce(2) })).status, 200);
  assert.equal(h.host().deck_fail_beats, 1);
  assert.equal(h.host().deck_fail_since, failedSince);
  assert.equal(h.host().last_beat_at, h.now());

  h.advance(120);
  assert.equal((await h.beat({ deck_ok: false })).json.state, "unhealthy");
  assert.equal(h.host().deck_fail_beats, 2);
});

test("planBeat is a pure decision: ordering, deck failure counting, and reset after an outage", () => {
  const cfg = { unhealthySec: 120 };
  const row = { boot_id: "b-00000001", last_seq: 3, last_sent_at: T0, state: "up", deck_fail_since: null, deck_fail_beats: 0 };
  const beat = (o = {}) => ({ boot_id: "b-00000001", seq: 4, sent_at: T0 + 60, deck_ok: true, ...o });
  assert.deepEqual(planBeat(row, beat({ seq: 3 }), T0 + 60, cfg), { reject: "stale_seq" });
  assert.equal(planBeat(row, beat({ deck_ok: false }), T0 + 60, cfg).target, "up");
  const failing = { ...row, deck_fail_since: T0 - 60, deck_fail_beats: 2 };
  assert.equal(planBeat(failing, beat({ deck_ok: false }), T0 + 60, cfg).target, "unhealthy");
  const wasDown = { ...failing, state: "down" };
  const p = planBeat(wasDown, beat({ deck_ok: false }), T0 + 60, cfg);
  assert.equal(p.target, "up", "first beat after an outage restarts the deck-failure clock");
  assert.equal(p.failBeats, 1);
  assert.throws(() => parseBeat(ENC.encode("[]")), /bad_request/);
});

// ---------------------------------------------------------------------------------------------
// Outage, delivery, retries

test("host silence -> down: pending pushes commit with the transition and the same cron delivers them", async () => {
  const h = await setup({ subs: 2 });
  await h.beat();
  h.advance(LIMITS.clockSkewSec); // 90s
  await h.beat();
  h.advance(299);
  await h.cron();
  assert.equal(h.host().state, "up", "299s of silence is not an outage");
  assert.equal(h.push.sent.length, 0);
  h.advance(1);
  const summary = await h.cron();
  assert.equal(summary.silence.transition, "up->down");
  const row = h.host();
  assert.equal(row.state, "down");
  assert.equal(row.last_cron_at, h.now());
  assert.equal(row.vapid_key_id, h.fingerprint);
  const rows = h.pushes();
  assert.equal(rows.length, 2, "one pending push per active subscription");
  for (const p of rows) {
    assert.equal(p.kind, "down");
    assert.equal(p.ttl_sec, PUSH_TTL.down);
    assert.equal(p.tag, tagFor(HOST, row.incident_id));
    assert.equal(p.accepted_at, h.now());
    assert.equal(p.attempts, 1);
    assert.equal(p.last_status, 201);
  }
  assert.equal(h.push.sent.length, 2);
  for (const item of h.push.sent) {
    const hd = item.init.headers;
    assert.equal(item.init.redirect, "error");
    assert.equal(hd.TTL, "300");
    assert.equal(hd.Urgency, "high");
    assert.equal(hd["Content-Encoding"], "aes128gcm");
    assert.equal(hd.Topic, await topicForTag(rows[0].tag));
    assert.match(hd.Authorization, new RegExp(`^vapid t=[\\w-]+\\.[\\w-]+\\.[\\w-]+, k=${h.vapid.publicB64u}$`));
    const claims = JSON.parse(DEC.decode(b64uDecode(hd.Authorization.split(".")[1])));
    assert.equal(claims.aud, new URL(item.url).origin);
    const payload = await h.decrypted(item);
    assert.deepEqual(payload, { title: "Your home computer went offline", body: "Nothing heard from it for 5 minutes. Please check its power and internet. Tap for details.", url: "/", code: rows[0].tag });
  }
  // Still silent: no second alert, state stays down.
  h.advance(600);
  await h.cron();
  assert.equal(h.push.sent.length, 2);
  assert.equal(h.pushes().length, 2);
});

test("retry after 500 and 429 (Retry-After honoured) until accepted; 410 disables only that subscription", async () => {
  const h = await setup({ subs: 2 });
  const [apple, fcm] = h.subscribers;
  h.push.script(apple.endpoint, 500, { status: 429, headers: { "Retry-After": "200" } }, 201);
  h.push.script(fcm.endpoint, 410);
  await h.beat();
  h.advance(300);
  await h.cron();
  let [pa] = h.pushes(`sub_id IN (SELECT sub_id FROM subscriptions WHERE endpoint = '${apple.endpoint}')`);
  assert.equal(pa.last_status, 500);
  assert.equal(pa.next_attempt_at, h.now() + 60, "first retry after 60s");
  const [pf] = h.pushes(`sub_id IN (SELECT sub_id FROM subscriptions WHERE endpoint = '${fcm.endpoint}')`);
  assert.equal(pf.last_status, 410);
  assert.equal(pf.next_attempt_at, null);
  assert.ok(pf.failed_at);
  const subs = h.db.q("SELECT endpoint, disabled_at FROM subscriptions ORDER BY endpoint");
  assert.ok(subs.find(s => s.endpoint === fcm.endpoint).disabled_at, "410 disables the subscription");
  assert.equal(subs.find(s => s.endpoint === apple.endpoint).disabled_at, null);

  h.advance(30);
  await h.cron();
  assert.equal(h.push.sent.length, 2, "not due yet");
  h.advance(30);
  await h.cron();
  [pa] = h.pushes(`push_id = '${pa.push_id}'`);
  assert.equal(pa.last_status, 429);
  assert.equal(pa.next_attempt_at, h.now() + 200, "Retry-After beats the 120s backoff");
  h.advance(200);
  await h.cron();
  [pa] = h.pushes(`push_id = '${pa.push_id}'`);
  assert.equal(pa.accepted_at, h.now());
  assert.equal(pa.attempts, 3);
  assert.equal(h.push.sent.length, 4);
});

test("network errors back off exponentially and give up after max attempts", async () => {
  const h = await setup({ subs: 1 });
  h.push.script(h.subscribers[0].endpoint, "throw", 503, 503, 503, 503, 201);
  await h.beat();
  h.advance(300);
  const gaps = [];
  await h.cron();
  // Give this push a long TTL so all 5 exponential-backoff retries (900s span) run within TTL.
  h.db.sqlite.prepare("UPDATE pending_pushes SET ttl_sec = 1800").run();
  for (let i = 0; i < 10; i++) {
    const [p] = h.pushes();
    if (p.next_attempt_at === null) break;
    gaps.push(p.next_attempt_at - h.now());
    h.advance(p.next_attempt_at - h.now());
    await h.cron();
  }
  assert.deepEqual(gaps, [60, 120, 240, 480]);
  const [p] = h.pushes();
  assert.equal(p.attempts, LIMITS.maxAttempts);
  assert.ok(p.failed_at);
  assert.equal(p.accepted_at, null);
  assert.equal(h.push.sent.length, LIMITS.maxAttempts);
});

test("interrupted finalization and expired leases never exceed maxAttempts", async () => {
  const h = await setup({ subs: 1 });
  // Queue a down push without dispatching yet (broken VAPID), then give it a generous TTL.
  const good = h.env.VAPID_PRIVATE_KEY;
  await h.beat();
  h.advance(300);
  h.env.VAPID_PRIVATE_KEY = "garbage";
  await h.cron();
  h.env.VAPID_PRIVATE_KEY = good;
  h.db.sqlite.prepare("UPDATE pending_pushes SET ttl_sec = 3600").run();

  // Simulate an isolate killed mid-finalization on every single tick: claim commits (attempts += 1,
  // next_attempt_at = now + leaseSec), provider fetch runs, then the post-dispatch finals batch throws.
  const origBatch = h.db.batch.bind(h.db);
  let interruptFinals = true;
  h.db.batch = async stmts => {
    if (interruptFinals && stmts.some(s => /SET (accepted_at|failed_at|last_status)/.test(s.sql))) {
      throw new Error("simulated isolate crash before finalization");
    }
    return origBatch(stmts);
  };
  h.push.script(h.subscribers[0].endpoint, 503, 503, 503, 503, 503, 201, 201);

  for (let tick = 0; tick < LIMITS.maxAttempts + 3; tick++) {
    h.advance(LIMITS.leaseSec);
    await h.cron();
  }
  assert.equal(h.push.sent.length, LIMITS.maxAttempts, "expired leases must never dispatch past maxAttempts");
  let [p] = h.pushes();
  assert.equal(p.attempts, LIMITS.maxAttempts);
  assert.equal(p.accepted_at, null);

  // Once DB writes succeed again, the expired-lease row already at maxAttempts is finalized with 0 fetches.
  interruptFinals = false;
  h.advance(LIMITS.leaseSec);
  await h.cron();
  assert.equal(h.push.sent.length, LIMITS.maxAttempts, "finalizing exhausted lease performs 0 fetches");
  [p] = h.pushes();
  assert.equal(p.attempts, LIMITS.maxAttempts);
  assert.ok(p.failed_at, "exhausted row is marked failed");
  assert.equal(p.next_attempt_at, null);
});

test("aged push past ttl_sec expires pre-dispatch with 0 fetches; partially aged push sends reduced remainingTtl", async () => {
  // 1. Partially aged push (created at t0, ttl_sec=300, dispatched 120s later -> TTL header = 180).
  const h1 = await setup({ subs: 1 });
  const good1 = h1.env.VAPID_PRIVATE_KEY;
  await h1.beat();
  h1.advance(300);
  h1.env.VAPID_PRIVATE_KEY = "garbage";
  await h1.cron();
  assert.equal(h1.push.sent.length, 0);
  h1.env.VAPID_PRIVATE_KEY = good1;
  h1.advance(120);
  await h1.cron();
  assert.equal(h1.push.sent.length, 1);
  assert.equal(h1.push.sent[0].init.headers.TTL, String(PUSH_TTL.down - 120));
  assert.equal(h1.pushes()[0].accepted_at, h1.now());

  // 2. Push aged at/past ttl_sec (300s elapsed on ttl_sec=300 -> expired pre-dispatch with 0 fetches).
  const h2 = await setup({ subs: 1 });
  const good2 = h2.env.VAPID_PRIVATE_KEY;
  await h2.beat();
  h2.advance(300);
  h2.env.VAPID_PRIVATE_KEY = "garbage";
  await h2.cron();
  assert.equal(h2.push.sent.length, 0);
  h2.env.VAPID_PRIVATE_KEY = good2;
  h2.advance(PUSH_TTL.down);
  await h2.cron();
  assert.equal(h2.push.sent.length, 0, "expired push must never invoke fetch");
  const [expired] = h2.pushes();
  assert.equal(expired.attempts, 0);
  assert.equal(expired.failed_at, h2.now());
  assert.equal(expired.next_attempt_at, null);
  assert.equal(expired.accepted_at, null);
});

test("push fetch error logging emits fixed message + allowlisted category only and never logs endpoints or tokens", async () => {
  const secretToken = "PRIVATE-PUSH-TOKEN-9f8e7d6c5b4a";
  const secretEndpoint = `https://web.push.apple.com/${secretToken}`;
  const thrown = [
    Object.assign(new TypeError(`fetch failed for ${secretEndpoint}`), { name: "TypeError" }),
    Object.assign(new Error(`timed out calling ${secretEndpoint}`), { name: "TimeoutError" }),
    Object.assign(new Error(`unexpected failure at ${secretEndpoint}`), { name: `WeirdError(${secretToken})` }),
  ];
  const h = await setup({ subs: 1 });
  // Replace subscriber endpoint with the synthetic secret token URL and queue a down push.
  h.db.sqlite.prepare("UPDATE subscriptions SET endpoint = ?").run(secretEndpoint);
  await h.beat();
  h.advance(300);

  let idx = 0;
  h.push.fetch = async () => {
    const err = thrown[idx++];
    if (err) throw err;
    return new Response(null, { status: 201 });
  };

  const logged = [];
  const origError = console.error;
  console.error = (...args) => logged.push(args.map(String).join(" "));
  try {
    await h.cron(); // attempt 1: TypeError -> network
    h.db.sqlite.prepare("UPDATE pending_pushes SET ttl_sec = 1800").run();
    h.advance(60);
    await h.cron(); // attempt 2: TimeoutError -> timeout
    h.advance(120);
    await h.cron(); // attempt 3: custom name/message -> fetch_error
  } finally {
    console.error = origError;
  }

  assert.deepEqual(logged, [
    "watchdog: push fetch failed: network",
    "watchdog: push fetch failed: timeout",
    "watchdog: push fetch failed: fetch_error",
  ]);
  for (const line of logged) {
    assert.ok(!line.includes(secretToken), "must never log push token");
    assert.ok(!line.includes("web.push.apple.com"), "must never log push endpoint");
  }
});

test("an alert queued while VAPID is broken is not lost: it is delivered once keys are fixed", async () => {
  const h = await setup({ subs: 1 });
  const good = h.env.VAPID_PRIVATE_KEY;
  await h.beat();
  h.advance(300);
  h.env.VAPID_PRIVATE_KEY = "garbage";
  const s = await h.cron();
  assert.equal(h.host().state, "down");
  assert.equal(s.drain, null);
  assert.equal(h.push.sent.length, 0);
  assert.equal(h.pushes()[0].next_attempt_at, h.now());
  h.env.VAPID_PRIVATE_KEY = good;
  h.advance(60);
  await h.cron();
  assert.equal(h.push.sent.length, 1);
  assert.equal(h.pushes()[0].accepted_at, h.now());
});

// ---------------------------------------------------------------------------------------------
// Unhealthy vs down; recovery ordering

test("host alive but deck_ok=false for 2+ beats and 120s -> unhealthy 'Steer has stopped answering'", async () => {
  const h = await setup({ subs: 1 });
  await h.beat();
  h.advance(60);
  assert.equal((await h.beat({ deck_ok: false })).json.state, "up");
  h.advance(60);
  assert.equal((await h.beat({ deck_ok: false })).json.state, "up", "60s of failure is not enough");
  h.advance(60);
  const r = await h.beat({ deck_ok: false });
  assert.equal(r.json.state, "unhealthy");
  const row = h.host();
  assert.equal(row.state, "unhealthy");
  assert.equal(row.deck_ok, 0);
  const [p] = h.pushes();
  assert.equal(p.kind, "unhealthy");
  assert.equal(p.title, "Steer has stopped answering");
  assert.equal(p.ttl_sec, 300);
  await h.cron();
  const payload = await h.decrypted(h.push.sent[0]);
  assert.equal(payload.title, "Steer has stopped answering");
  assert.equal(h.push.sent[0].init.headers.Urgency, "high");
  // Still failing: no repeat alert.
  h.advance(60);
  assert.equal((await h.beat({ deck_ok: false })).json.state, "unhealthy");
  await h.cron();
  assert.equal(h.push.sent.length, 1);
  // Status shows the distinction.
  const st = await h.wd.fetch(new Request("https://wd.example.workers.dev/status", { headers: { Authorization: `Bearer ${ADMIN}` } }), h.env);
  const body = await st.json();
  assert.equal(body.state, "unhealthy");
  assert.equal(body.deck_ok, false);
});

test("unhealthy -> down escalates the same incident and supersedes the unsent unhealthy alert", async () => {
  const h = await setup({ subs: 1 });
  h.push.script(h.subscribers[0].endpoint, 500);
  await h.beat({ deck_ok: false });
  h.advance(60);
  await h.beat({ deck_ok: false });
  h.advance(60);
  await h.beat({ deck_ok: false });
  assert.equal(h.host().state, "unhealthy");
  const incident = h.host().incident_id;
  await h.cron(); // unhealthy push fails with 500, retry pending
  h.advance(300);
  await h.cron();
  const row = h.host();
  assert.equal(row.state, "down");
  assert.equal(row.incident_id, incident, "same incident, same tag");
  const rows = h.pushes();
  const unhealthy = rows.find(p => p.kind === "unhealthy");
  const down = rows.find(p => p.kind === "down");
  assert.equal(unhealthy.superseded_at, h.now());
  assert.equal(unhealthy.next_attempt_at, null);
  assert.equal(down.tag, unhealthy.tag);
  assert.equal(down.accepted_at, h.now());
});

test("recovery after a delivered outage queues 'Your home computer is back' (TTL 600, same tag) on the next cron", async () => {
  const h = await setup({ subs: 2 });
  await h.beat();
  h.advance(300);
  await h.cron();
  const incident = h.host().incident_id;
  h.advance(420);
  const r = await h.beat();
  assert.equal(r.json.state, "up");
  const ups = h.pushes("kind = 'up'");
  assert.equal(ups.length, 2);
  for (const p of ups) {
    assert.equal(p.ttl_sec, PUSH_TTL.up);
    assert.equal(p.tag, tagFor(HOST, incident));
    assert.equal(p.title, "Your home computer is back");
    assert.equal(p.body, "It was offline for 12 minutes. Nothing for you to do.");
  }
  await h.cron();
  const sentUp = h.push.sent.slice(2);
  assert.equal(sentUp.length, 2);
  assert.equal(sentUp[0].init.headers.TTL, "600");
  assert.equal(sentUp[0].init.headers.Urgency, "normal");
  assert.equal((await h.decrypted(sentUp[0])).title, "Your home computer is back");
});

test("recovery CAS suppresses an obsolete unsent 'down' and still closes the loop for an attempted one", async () => {
  const h = await setup({ subs: 1 });
  h.push.script(h.subscribers[0].endpoint, 500, 201);
  await h.beat();
  h.advance(300);
  await h.cron(); // down attempted once, 500, retry in 60s
  h.advance(30);
  await h.beat(); // back before the retry
  const down = h.pushes("kind = 'down'")[0];
  assert.equal(down.superseded_at, h.now());
  assert.equal(down.next_attempt_at, null);
  const up = h.pushes("kind = 'up'");
  assert.equal(up.length, 1, "the phone may have seen the attempt, so it gets the all-clear");
  h.advance(60);
  await h.cron();
  assert.equal(h.push.sent.length, 2);
  assert.equal((await h.decrypted(h.push.sent[1])).title, "Your home computer is back", "the stale 'offline' is never retried after recovery");
});

test("an outage that was never announced is not followed by a confusing 'back online'", async () => {
  const h = await setup({ subs: 1 });
  const good = h.env.VAPID_PRIVATE_KEY;
  await h.beat();
  h.advance(300);
  h.env.VAPID_PRIVATE_KEY = "garbage"; // drain cannot run, the down push stays unattempted
  await h.cron();
  h.env.VAPID_PRIVATE_KEY = good;
  h.advance(20);
  await h.beat();
  assert.equal(h.host().state, "up");
  assert.equal(h.pushes("kind = 'down'")[0].superseded_at, h.now());
  assert.equal(h.pushes("kind = 'up'").length, 0);
  h.advance(60);
  await h.cron();
  assert.equal(h.push.sent.length, 0);
});

test("recovery loses the CAS to a concurrent writer: 409, and no orphan 'up' rows are committed", async () => {
  const h = await setup({ subs: 1 });
  await h.beat();
  h.advance(300);
  await h.cron();
  h.advance(30);
  // Another writer changes the host row between this beat's read and its batch.
  h.db.beforeBatch = db => db.sqlite.prepare("UPDATE hosts SET transition_id = 'someone-else'").run();
  const r = await h.beat();
  assert.equal(r.status, 409);
  assert.equal(r.json.error, "conflict");
  assert.equal(h.host().state, "down");
  assert.equal(h.pushes("kind = 'up'").length, 0);
  assert.equal(h.pushes("kind = 'down'")[0].superseded_at, null);
  h.advance(5);
  assert.equal((await h.beat()).json.state, "up", "the next beat recovers cleanly");
});

test("overlapping cron ticks transition once and send each push once", async () => {
  const h = await setup({ subs: 2 });
  await h.beat();
  h.advance(300);
  const [a, b] = await Promise.all([h.cron(), h.cron()]);
  const transitions = [a, b].filter(s => s.silence && s.silence.transition).length;
  assert.equal(transitions, 1);
  assert.equal(h.pushes().length, 2);
  assert.equal(h.push.sent.length, 2);
});

test("D1 failure: heartbeat answers 503 storage_unavailable, cron logs and survives", async () => {
  const h = await setup({ subs: 1 });
  await h.beat();
  h.db.failWith = "D1_ERROR: database unavailable";
  const r = await h.beat();
  assert.equal(r.status, 503);
  assert.deepEqual(r.json, { error: "storage_unavailable" });
  const s = await h.cron();
  assert.deepEqual(s.errors, ["silence", "drain", "prune"]);
  h.db.failWith = null;
  assert.equal((await h.beat()).status, 200);
});

test("cron prunes expired nonces via the expires_at index", async () => {
  const h = await setup({ subs: 0 });
  await h.beat();
  await h.beat();
  assert.equal(h.db.q("SELECT COUNT(*) AS n FROM nonces")[0].n, 2);
  h.advance(LIMITS.nonceTtlSec + 1);
  await h.beat();
  await h.cron();
  assert.equal(h.db.q("SELECT COUNT(*) AS n FROM nonces")[0].n, 1);
  const plan = h.db.q("EXPLAIN QUERY PLAN DELETE FROM nonces WHERE expires_at < 1").map(r => r.detail).join(" ");
  assert.match(plan, /nonces_expires_at/);
  const due = h.db
    .q("EXPLAIN QUERY PLAN SELECT push_id FROM pending_pushes WHERE accepted_at IS NULL AND superseded_at IS NULL AND next_attempt_at <= 1")
    .map(r => r.detail)
    .join(" ");
  assert.match(due, /pending_pushes_due/);
});

// ---------------------------------------------------------------------------------------------
// SSRF allowlist, admin auth, status

test("push endpoint allowlist: real providers only, https:443, no userinfo, no tricks", () => {
  for (const ok of ENDPOINTS.concat(["https://push.services.mozilla.com/x", "https://api.push.apple.com/x"])) {
    assert.ok(validatePushEndpoint(ok), ok);
  }
  const bad = [
    "http://web.push.apple.com/x",
    `https://${["10", "0", "0", "8"].join(".")}/x`,
    "https://127.0.0.1/x",
    "https://169.254.169.254/latest/meta-data",
    "https://localhost/x",
    "https://[::1]/x",
    "https://[fd12:3456:789a::1]/x",
    "https://web.push.apple.com:8443/x",
    "https://user:pass" + "@" + "web.push.apple.com/x",
    "https://user" + "@" + "fcm.googleapis.com/x",
    "https://evilpush.apple.com/x",
    "https://push.apple.com.evil.example/x",
    "https://fcm.googleapis.com.evil.example/x",
    "https://fcm.googleapis.com./x",
    "https://example.com/?u=https://fcm.googleapis.com/",
    "https://fcm.googleapis.com/x?token=abc",
    `https://wns2-par02p.notify.windows.com/w/?token=a&redirect=http://${["10", "0", "0", "1"].join(".")}`,
    "https://fcm.googleapis.com/x#frag",
    "ftp://fcm.googleapis.com/x",
    "javascript:alert(1)",
    "https://" + "a".repeat(1100) + ".fcm.googleapis.com/x",
    "",
    null,
  ];
  for (const b of bad) assert.equal(validatePushEndpoint(b), null, String(b));
});

test("admin subscription sync: bearer required before body read, validates every entry, VAPID-bound", async () => {
  const h = await setup({ subs: 0 });
  const sub = await makeSubscriber(ENDPOINTS[0]);
  const entry = { endpoint: sub.endpoint, p256dh: sub.p256dh, auth: sub.auth };
  const before = h.db.calls;
  assert.equal((await h.admin("/admin/subscriptions", { vapid_key_id: h.fingerprint, subscriptions: [entry] }, "wrong-token")).status, 401);
  assert.equal((await h.admin("/admin/subscriptions", { vapid_key_id: h.fingerprint, subscriptions: [entry] }, SECRET)).status, 401, "heartbeat secret is not an admin token");
  assert.equal(h.db.calls, before);

  for (const endpoint of ["http://web.push.apple.com/x", "https://localhost/x", `https://${["10", "1", "2", "3"].join(".")}/x`, "https://web.push.apple.com:444/x", "https://a:b" + "@" + "web.push.apple.com/x", "https://attacker.example/x"]) {
    const r = await h.admin("/admin/subscriptions", { vapid_key_id: h.fingerprint, subscriptions: [{ ...entry, endpoint }] });
    assert.equal(r.status, 400, endpoint);
    assert.equal(r.json.error, "invalid_subscription");
  }
  const offCurve = b64uEncode(concatBytes(Uint8Array.of(4), new Uint8Array(64).fill(7)));
  assert.equal((await h.admin("/admin/subscriptions", { vapid_key_id: h.fingerprint, subscriptions: [{ ...entry, p256dh: offCurve }] })).status, 400);
  assert.equal((await h.admin("/admin/subscriptions", { vapid_key_id: h.fingerprint, subscriptions: [{ ...entry, auth: "AAAA" }] })).status, 400);
  const five = Array.from({ length: 5 }, () => entry);
  assert.equal((await h.admin("/admin/subscriptions", { vapid_key_id: h.fingerprint, subscriptions: five })).json.error, "too_many_subscriptions");
  const mismatch = await h.admin("/admin/subscriptions", { vapid_key_id: "sha256:0000000000000000", subscriptions: [entry] });
  assert.equal(mismatch.status, 409);
  assert.equal(mismatch.json.error, "vapid_mismatch");
  assert.equal(h.db.q("SELECT COUNT(*) AS n FROM subscriptions")[0].n, 0, "nothing stored from any rejected sync");

  const ok = await h.admin("/admin/subscriptions", { vapid_key_id: h.fingerprint, subscriptions: [entry, entry] });
  assert.equal(ok.status, 200);
  assert.equal(ok.json.active_subscriptions, 1);
  // A later sync replaces the set: the old endpoint is disabled, not deleted.
  const sub2 = await makeSubscriber(ENDPOINTS[1]);
  await h.admin("/admin/subscriptions", { vapid_key_id: h.fingerprint, subscriptions: [{ endpoint: sub2.endpoint, p256dh: sub2.p256dh, auth: sub2.auth }] });
  const rows = h.db.q("SELECT endpoint, disabled_at, vapid_key_id FROM subscriptions ORDER BY endpoint");
  assert.equal(rows.length, 2);
  assert.ok(rows.find(r => r.endpoint === sub.endpoint).disabled_at);
  assert.equal(rows.find(r => r.endpoint === sub2.endpoint).disabled_at, null);
  assert.equal(rows[0].vapid_key_id, h.fingerprint);
});

test("pushes bound to a rotated-away VAPID key are retired, not sent with the wrong key", async () => {
  const h = await setup({ subs: 1 });
  await h.beat();
  const next = await makeVapid();
  h.env.VAPID_PRIVATE_KEY = next.pem;
  h.env.VAPID_PUBLIC_KEY = next.publicB64u;
  h.advance(300);
  await h.cron();
  assert.equal(h.push.sent.length, 0);
  const [p] = h.pushes();
  assert.ok(p.failed_at);
  assert.equal(p.last_status, 0);
});

test("redirects are errors on the real fetch, so a push service cannot bounce the Worker elsewhere", async () => {
  const srv = http.createServer((req, res) => {
    res.writeHead(302, { Location: "http://127.0.0.1:1/internal" });
    res.end();
  });
  await new Promise(r => srv.listen(0, "127.0.0.1", r));
  const { port } = srv.address();
  try {
    await assert.rejects(fetch(`http://127.0.0.1:${port}/`, { method: "POST", redirect: "error", signal: AbortSignal.timeout(2000) }));
  } finally {
    srv.close();
  }
  const sub = await makeSubscriber(ENDPOINTS[0]);
  const v = await makeVapid();
  const vapid = await importVapidKeys({ privateKey: v.pem, subject: "mailto:ops@example.com" });
  const { init } = await buildPushRequest(sub, { title: "x" }, vapid, { ttl: 300, nowSec: T0 });
  assert.equal(init.redirect, "error");
});

test("GET /status needs auth and returns safe metadata only (no endpoints, keys or secrets)", async () => {
  const h = await setup({ subs: 2 });
  await h.beat({ deck_ok: true });
  const url = "https://wd.example.workers.dev/status";
  assert.equal((await h.wd.fetch(new Request(url), h.env)).status, 401);
  assert.equal((await h.wd.fetch(new Request(url, { headers: { Authorization: `Bearer ${SECRET}` } }), h.env)).status, 401, "never send the HMAC secret as a bearer");
  const res = await h.wd.fetch(new Request(url, { headers: { Authorization: `Bearer ${ADMIN}` } }), h.env);
  assert.equal(res.status, 200);
  const text = await res.text();
  const body = JSON.parse(text);
  assert.deepEqual(Object.keys(body).sort(), [
    "active_subscriptions", "deck_ok", "host_id", "last_beat_at", "last_cron_at", "last_outage", "pending_pushes", "server_time", "state", "vapid_fingerprint", "vapid_ok",
  ]);
  assert.equal(body.state, "up");
  assert.equal(body.active_subscriptions, 2);
  assert.equal(body.vapid_fingerprint, h.fingerprint);
  for (const leak of [SECRET, ADMIN, h.vapid.publicB64u, "push.apple.com", h.subscribers[0].p256dh, h.subscribers[0].auth, "PRIVATE"]) {
    assert.ok(!text.includes(leak), `status leaked ${leak.slice(0, 12)}`);
  }
  // HMAC-signed timestamp (what the home sender's --status uses).
  const ts = String(h.now());
  const sig = await signMessage(SECRET, "GET\n/status\n", ts);
  const signed = await h.wd.fetch(new Request(url, { headers: { "X-Watchdog-Timestamp": ts, "X-Watchdog-Signature": sig } }), h.env);
  assert.equal(signed.status, 200);
  const old = String(h.now() - 600);
  const oldSig = await signMessage(SECRET, "GET\n/status\n", old);
  assert.equal((await h.wd.fetch(new Request(url, { headers: { "X-Watchdog-Timestamp": old, "X-Watchdog-Signature": oldSig } }), h.env)).status, 401);
});

test("admin test push queues a fixed notification for active subscriptions", async () => {
  const h = await setup({ subs: 2 });
  assert.equal((await h.admin("/admin/test-push", {}, "nope")).status, 401);
  const r = await h.admin("/admin/test-push", {});
  assert.deepEqual(r.json, { ok: true, queued: 2 });
  await h.cron();
  assert.equal(h.push.sent.length, 2);
  const payload = await h.decrypted(h.push.sent[0]);
  assert.equal(payload.title, "Test alert");
  assert.equal(h.push.sent[0].init.headers.TTL, "60");
});

test("fails closed on misconfiguration and unknown routes", async () => {
  const h = await setup({ subs: 0 });
  const req = () => new Request("https://wd.example.workers.dev/status", { headers: { Authorization: `Bearer ${ADMIN}` } });
  for (const bad of [
    { WATCHDOG_HEARTBEAT_SECRET: "short" },
    { WATCHDOG_ADMIN_TOKEN: SECRET },
    { WATCHDOG_HOST_ID: "Not Valid" },
    { OUTAGE_THRESHOLD_SEC: "30" },
    { DB: undefined },
  ]) {
    const res = await h.wd.fetch(req(), { ...h.env, ...bad });
    assert.equal(res.status, 500, JSON.stringify(Object.keys(bad)));
    assert.deepEqual(await res.json(), { error: "misconfigured" });
  }
  assert.equal((await h.wd.fetch(new Request("https://wd.example.workers.dev/"), h.env)).status, 404);
  assert.equal((await h.wd.fetch(new Request("https://wd.example.workers.dev/admin/subscriptions"), h.env)).status, 405);
  assert.ok(await safeEqual("abc", "abc"));
  assert.ok(!(await safeEqual("abc", "abcd")));
});

test("the length in the 'back' message counts from the last time the computer was heard, not from the alert", async () => {
  const h = await setup({ subs: 1 });
  await h.beat();
  h.advance(300);
  await h.cron();
  h.advance(60);
  await h.beat();
  assert.equal(h.pushes("kind = 'up'")[0].body, "It was offline for 6 minutes. Nothing for you to do.");
  const [o] = h.db.q("SELECT * FROM outages");
  assert.equal(o.ended_at - o.started_at, 360);
  assert.equal(o.kind, "down");
});

test("a Steer failure is measured from its first failed check, and turning into silence stays one outage", async () => {
  const h = await setup({ subs: 1 });
  for (let i = 0; i < 3; i++) {
    if (i) h.advance(60);
    await h.beat({ deck_ok: false });
  }
  assert.equal(h.host().state, "unhealthy");
  const first = h.db.q("SELECT * FROM outages");
  assert.equal(first.length, 1);
  assert.equal(h.now() - first[0].started_at, 120);
  await h.cron();
  h.advance(300);
  await h.cron();
  const rows = h.db.q("SELECT * FROM outages");
  assert.equal(rows.length, 1, "one incident, one outage");
  assert.equal(rows[0].kind, "down");
  assert.equal(h.now() - rows[0].started_at, 300);
});

test("Steer working again reports the whole failure", async () => {
  const h = await setup({ subs: 1 });
  for (let i = 0; i < 3; i++) {
    if (i) h.advance(60);
    await h.beat({ deck_ok: false });
  }
  await h.cron();
  h.advance(60);
  await h.beat();
  const [up] = h.pushes("kind = 'up'");
  assert.equal(up.title, "Steer is working again");
  assert.equal(up.body, "It was out for 3 minutes. Nothing for you to do.");
});

test("an outage is recorded even when no phone could be alerted, and /status reports it", async () => {
  const h = await setup({ subs: 0 });
  await h.beat();
  const start = h.now();
  h.advance(300);
  await h.cron();
  assert.equal(h.pushes().length, 0);
  const status = async () => (await h.wd.fetch(new Request("https://wd.example.workers.dev/status", { headers: { Authorization: `Bearer ${ADMIN}` } }), h.env)).json();
  assert.deepEqual((await status()).last_outage, { kind: "down", started_at: start, ended_at: null });
  h.advance(30);
  await h.beat();
  assert.deepEqual((await status()).last_outage, { kind: "down", started_at: start, ended_at: start + 330 });
});

test("a lost race records no outage", async () => {
  const h = await setup({ subs: 1 });
  await h.beat();
  h.advance(300);
  await Promise.all([h.cron(), h.cron()]);
  assert.equal(h.db.q("SELECT COUNT(*) AS n FROM outages")[0].n, 1);
});

test("old outages are pruned, an open one never is", async () => {
  const h = await setup();
  await h.beat();
  const put = (...row) => h.db.q("INSERT INTO outages VALUES (?, ?, 'down', ?, ?)", ...row);
  put("old", HOST, h.now() - LIMITS.outageRetentionSec - 100, h.now() - LIMITS.outageRetentionSec - 50);
  put("recent", HOST, h.now() - 500, h.now() - 400);
  put("open", HOST, h.now() - LIMITS.outageRetentionSec - 100, null);
  await h.cron();
  assert.deepEqual(h.db.q("SELECT incident_id FROM outages ORDER BY incident_id").map(r => r.incident_id), ["open", "recent"]);
});

test("plainDuration reads like a person wrote it", () => {
  const cases = { 5: "1 minute", 60: "1 minute", 360: "6 minutes", 3600: "1 hour", 3900: "1 hour 5 minutes", 7260: "2 hours 1 minute", 86400: "1 day", 183600: "2 days 3 hours" };
  for (const [sec, text] of Object.entries(cases)) assert.equal(plainDuration(Number(sec)), text);
});

test("status page: opens without home or sign-in, says what happened, and shows nothing private", async () => {
  const h = await setup({ subs: 1 });
  const path = await pagePath(SECRET);
  assert.match(path, /^\/s\/[A-Za-z0-9_-]{43}$/);
  const open = (p = path, method = "GET") => h.wd.fetch(new Request(`https://wd.example.workers.dev${p}`, { method }), h.env);
  const page = async () => (await open()).text();
  assert.match(await page(), /Nothing to show yet/);
  await h.beat();
  assert.match(await page(), /Your home computer is online/);
  h.advance(200);
  assert.match(await page(), /has gone quiet/);
  h.advance(100);
  await h.cron();
  h.advance(120);
  const r = await open();
  const html = await r.text();
  assert.match(html, /<h1>Your home computer is offline<\/h1>/);
  assert.match(html, /Last heard from 7 minutes ago/);
  assert.match(html, /Check that the power is on at home/);
  assert.match(html, /Offline for 7 minutes so far/);
  assert.equal(r.headers.get("Cache-Control"), "no-store");
  assert.equal(r.headers.get("Referrer-Policy"), "no-referrer");
  const nonce = /<script nonce="([0-9a-f]{32})">/.exec(html)[1];
  assert.ok(r.headers.get("Content-Security-Policy").includes(`script-src 'nonce-${nonce}'`));
  for (const secret of [SECRET, ADMIN, h.subscribers[0].endpoint, h.host().boot_id, h.host().incident_id, path]) assert.ok(!html.includes(secret));
  await h.beat();
  const back = await page();
  assert.match(back, /Your home computer is online/);
  assert.match(back, /Offline for 7 minutes, from/);
  assert.equal((await open(path, "POST")).status, 405);
  for (const wrong of ["/s/", "/s/" + "A".repeat(43), path + "x", path.slice(0, -1), path + "/"]) {
    const w = await open(wrong);
    assert.equal(w.status, 404, wrong);
    assert.deepEqual(await w.json(), { error: "not_found" });
  }
});

test("status page while Steer itself is down names Steer, not the power", async () => {
  const h = await setup({ subs: 1 });
  for (let i = 0; i < 3; i++) {
    if (i) h.advance(60);
    await h.beat({ deck_ok: false });
  }
  const html = await (await h.wd.fetch(new Request(`https://wd.example.workers.dev${await pagePath(SECRET)}`), h.env)).text();
  assert.match(html, /Steer has stopped answering/);
  assert.match(html, /has not worked for 2 minutes/);
  assert.doesNotMatch(html, /power is on/);
});

test("no internal word reaches a person, in an alert or on the page", async () => {
  const internal = /heart ?beat|watchdog|\bworker\b|\bbeats?\b|subscription|\bhost\b|\bcron\b|\bdeck\b/i;
  const h = await setup({ subs: 1 });
  const seen = [];
  const look = async () => seen.push((await (await h.wd.fetch(new Request(`https://wd.example.workers.dev${await pagePath(SECRET)}`), h.env)).text()).replace(/<(style|script)[\s\S]*?<\/\1>|<[^>]+>/g, " "));
  await h.beat(); await look();
  h.advance(200); await look();
  h.advance(100); await h.cron(); await look();
  h.advance(60); await h.beat(); await look();
  for (let i = 0; i < 3; i++) { h.advance(60); await h.beat({ deck_ok: false }); }
  await look();
  h.advance(60); await h.beat();
  await h.wd.fetch(new Request("https://wd.example.workers.dev/admin/test-push", { method: "POST", headers: { Authorization: `Bearer ${ADMIN}` } }), h.env);
  const rows = h.pushes();
  assert.deepEqual([...new Set(rows.map(r => r.kind))].sort(), ["down", "test", "unhealthy", "up"]);
  for (const text of [...seen, ...rows.map(r => `${r.title} ${r.body}`)]) assert.doesNotMatch(text, internal);
});

test("deploy template ships placeholders only: D1 binding, 1-minute cron, no account or database ids", () => {
  const toml = fs.readFileSync(path.join(HERE, "wrangler.toml"), "utf8");
  assert.match(toml, /^main = "worker\.js"$/m);
  assert.match(toml, /compatibility_flags = \["fetch_redirect_error"\]/);
  assert.match(toml, /crons = \["\*\/1 \* \* \* \*"\]/);
  assert.match(toml, /binding = "DB"/);
  assert.match(toml, /^OUTAGE_THRESHOLD_SEC = "300"$/m);
  assert.doesNotMatch(toml, /^account_id\s*=/m);
  assert.doesNotMatch(toml, /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/, "no real database id");
  for (const secret of ["WATCHDOG_HEARTBEAT_SECRET", "WATCHDOG_ADMIN_TOKEN", "VAPID_PRIVATE_KEY"]) {
    assert.doesNotMatch(toml, new RegExp(`^${secret}\\s*=`, "m"), `${secret} must be a wrangler secret, not a var`);
  }
  assert.match(SCHEMA, /CREATE INDEX IF NOT EXISTS nonces_expires_at ON nonces \(expires_at\)/);
  assert.match(SCHEMA, /CREATE INDEX IF NOT EXISTS pending_pushes_due ON pending_pushes \(accepted_at, superseded_at, next_attempt_at\)/);
  assert.doesNotMatch(SCHEMA, /mailbox/i, "watchdog-only: no mailbox tables");
});
