// webpush_cf.js: pure Web Crypto Web Push for Cloudflare Workers (and Node >= 20 for tests).
//
// - RFC 8188 aes128gcm content coding (single record, 0x02 final-record delimiter).
// - RFC 8291 message encryption (ephemeral ECDH P-256 + HKDF-SHA256 + AES-128-GCM).
// - RFC 8292 VAPID (ES256 JWT, `Authorization: vapid t=..., k=...`).
//
// Zero runtime dependencies: only `crypto.subtle`, `crypto.getRandomValues`, TextEncoder and atob/btoa.
// Verified against the RFC 8188 section 3.1 and RFC 8291 appendix A vectors in test_watchdog.mjs.

const ENC = new TextEncoder();
const CEK_INFO = ENC.encode("Content-Encoding: aes128gcm\0");
const NONCE_INFO = ENC.encode("Content-Encoding: nonce\0");
const KEY_INFO_PREFIX = ENC.encode("WebPush: info\0");
const RECORD_SIZE = 4096;
// RFC 8291 section 4: 4096 - 86 (header with a 65-octet key id) - 16 (tag) - 1 (delimiter).
export const MAX_PLAINTEXT_BYTES = 3993;
const B64U_RE = /^[A-Za-z0-9_-]*$/;
const JWT_TTL_SEC = 12 * 3600; // RFC 8292: exp must be no more than 24h ahead.

export class WebPushError extends Error {}

export function b64uEncode(bytes) {
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function b64uDecode(text) {
  if (typeof text !== "string" || !B64U_RE.test(text) || text.length % 4 === 1) {
    throw new WebPushError("invalid base64url");
  }
  const bin = atob(text.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - (text.length % 4)) % 4));
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export function concatBytes(...parts) {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let off = 0;
  for (const p of parts) {
    out.set(p, off);
    off += p.length;
  }
  return out;
}

function hex(bytes) {
  return Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
}

export async function sha256(bytes) {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
}

// HKDF-SHA256 extract+expand in one call (RFC 5869).
export async function hkdf(salt, ikm, info, length) {
  const key = await crypto.subtle.importKey("raw", ikm, "HKDF", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits({ name: "HKDF", hash: "SHA-256", salt, info }, key, length * 8);
  return new Uint8Array(bits);
}

// RFC 8188: one record, header = salt(16) || rs(uint32) || idlen(1) || keyid.
export async function encryptRecord({ ikm, salt, plaintext, keyid = new Uint8Array(0), rs = RECORD_SIZE }) {
  if (salt.length !== 16) throw new WebPushError("salt must be 16 bytes");
  if (keyid.length > 255) throw new WebPushError("keyid too long");
  if (plaintext.length + 1 + 16 > rs) throw new WebPushError("plaintext exceeds one record");
  const cek = await hkdf(salt, ikm, CEK_INFO, 16);
  const nonce = await hkdf(salt, ikm, NONCE_INFO, 12);
  const key = await crypto.subtle.importKey("raw", cek, { name: "AES-GCM" }, false, ["encrypt"]);
  const padded = concatBytes(plaintext, Uint8Array.of(2));
  const ct = new Uint8Array(await crypto.subtle.encrypt({ name: "AES-GCM", iv: nonce, tagLength: 128 }, key, padded));
  const header = new Uint8Array(21 + keyid.length);
  header.set(salt, 0);
  new DataView(header.buffer).setUint32(16, rs, false);
  header[20] = keyid.length;
  header.set(keyid, 21);
  return concatBytes(header, ct);
}

export function decodeSubscriptionKeys(p256dh, auth) {
  const uaPublic = b64uDecode(p256dh);
  const authSecret = b64uDecode(auth);
  if (uaPublic.length !== 65 || uaPublic[0] !== 0x04) throw new WebPushError("p256dh must be an uncompressed P-256 point");
  if (authSecret.length !== 16) throw new WebPushError("auth must be 16 bytes");
  return { uaPublic, authSecret };
}

// RFC 8291 section 3. `opts.salt` / `opts.asKeyPair` exist only to replay the RFC test vector.
export async function encryptWebPush(plaintext, { p256dh, auth }, opts = {}) {
  if (plaintext.length > MAX_PLAINTEXT_BYTES) throw new WebPushError("payload too large");
  const { uaPublic, authSecret } = decodeSubscriptionKeys(p256dh, auth);
  const ecdhAlg = { name: "ECDH", namedCurve: "P-256" };
  const uaKey = await crypto.subtle.importKey("raw", uaPublic, ecdhAlg, false, []);
  const asKeys = opts.asKeyPair || (await crypto.subtle.generateKey(ecdhAlg, true, ["deriveBits"]));
  const asPublic = new Uint8Array(await crypto.subtle.exportKey("raw", asKeys.publicKey));
  const ecdhSecret = new Uint8Array(await crypto.subtle.deriveBits({ name: "ECDH", public: uaKey }, asKeys.privateKey, 256));
  const ikm = await hkdf(authSecret, ecdhSecret, concatBytes(KEY_INFO_PREFIX, uaPublic, asPublic), 32);
  const salt = opts.salt || crypto.getRandomValues(new Uint8Array(16));
  return encryptRecord({ ikm, salt, plaintext, keyid: asPublic, rs: RECORD_SIZE });
}

// ---------------------------------------------------------------------------------------------
// VAPID (RFC 8292)

function pemToDer(pem) {
  const m = /-----BEGIN PRIVATE KEY-----([A-Za-z0-9+/=\s]+)-----END PRIVATE KEY-----/.exec(pem);
  if (!m) throw new WebPushError("VAPID private key PEM must be PKCS#8 (BEGIN PRIVATE KEY)");
  const bin = atob(m[1].replace(/\s+/g, ""));
  return Uint8Array.from(bin, c => c.charCodeAt(0));
}

function rawPublicToXY(raw) {
  if (raw.length !== 65 || raw[0] !== 0x04) throw new WebPushError("VAPID public key must be a 65-byte uncompressed P-256 point");
  return { x: b64uEncode(raw.subarray(1, 33)), y: b64uEncode(raw.subarray(33, 65)) };
}

/** Short stable id for a VAPID public key: "sha256:" + 16 hex chars. Never derived from private material. */
export async function vapidFingerprint(publicRaw) {
  return "sha256:" + hex(await sha256(publicRaw)).slice(0, 16);
}

/**
 * Load VAPID keys. `privateKey` accepts a PKCS#8 PEM (what Steer's vapid.json stores), a P-256 JWK JSON
 * string, or a bare base64url `d` scalar (then `publicKey` is required). The public key is always derived
 * from the private key and must match `publicKey` when one is configured, so a half-rotated pair fails closed.
 */
export async function importVapidKeys({ privateKey, publicKey, subject }) {
  if (typeof subject !== "string" || !/^(mailto:[^\s@]+@[^\s@]+|https:\/\/[^\s]+)$/.test(subject)) {
    throw new WebPushError("VAPID subject must be a mailto: or https: URL");
  }
  const priv = String(privateKey || "").trim();
  if (!priv) throw new WebPushError("VAPID private key missing");
  const ecdsa = { name: "ECDSA", namedCurve: "P-256" };
  let jwk;
  if (priv.startsWith("-----BEGIN")) {
    const k = await crypto.subtle.importKey("pkcs8", pemToDer(priv), ecdsa, true, ["sign"]);
    jwk = await crypto.subtle.exportKey("jwk", k);
  } else if (priv.startsWith("{")) {
    let parsed;
    try {
      parsed = JSON.parse(priv);
    } catch {
      throw new WebPushError("VAPID private JWK is not valid JSON");
    }
    if (parsed.kty !== "EC" || parsed.crv !== "P-256" || typeof parsed.d !== "string") {
      throw new WebPushError("VAPID private JWK must be an EC P-256 private key");
    }
    jwk = { kty: "EC", crv: "P-256", d: parsed.d, x: parsed.x, y: parsed.y };
  } else {
    if (!publicKey) throw new WebPushError("a bare VAPID private scalar needs VAPID_PUBLIC_KEY");
    if (b64uDecode(priv).length !== 32) throw new WebPushError("VAPID private scalar must be 32 bytes");
    jwk = { kty: "EC", crv: "P-256", d: priv, ...rawPublicToXY(b64uDecode(String(publicKey).trim())) };
  }
  let signingKey;
  try {
    signingKey = await crypto.subtle.importKey("jwk", { ...jwk, ext: false }, ecdsa, false, ["sign"]);
  } catch {
    throw new WebPushError("VAPID private key is not a valid P-256 key");
  }
  const publicRaw = concatBytes(Uint8Array.of(4), b64uDecode(jwk.x), b64uDecode(jwk.y));
  const publicB64u = b64uEncode(publicRaw);
  if (publicKey && String(publicKey).trim() !== publicB64u) {
    throw new WebPushError("VAPID_PUBLIC_KEY does not match the private key");
  }
  // Prove the private scalar really belongs to the (x, y) we advertise: a JWK import does not check that.
  const probe = ENC.encode("steer-watchdog-vapid-selfcheck");
  const sig = await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, signingKey, probe);
  const verifyKey = await crypto.subtle.importKey("raw", publicRaw, ecdsa, false, ["verify"]);
  if (!(await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, verifyKey, sig, probe))) {
    throw new WebPushError("VAPID private key does not match its public key");
  }
  return { signingKey, publicRaw, publicB64u, fingerprint: await vapidFingerprint(publicRaw), subject };
}

export async function buildVapidJwt(audience, vapid, nowSec) {
  const header = b64uEncode(ENC.encode(JSON.stringify({ typ: "JWT", alg: "ES256" })));
  const claims = b64uEncode(ENC.encode(JSON.stringify({ aud: audience, exp: nowSec + JWT_TTL_SEC, sub: vapid.subject })));
  const input = ENC.encode(`${header}.${claims}`);
  // Web Crypto ECDSA already returns the raw r||s (IEEE P1363) form JWS ES256 needs.
  const sig = new Uint8Array(await crypto.subtle.sign({ name: "ECDSA", hash: "SHA-256" }, vapid.signingKey, input));
  return `${header}.${claims}.${b64uEncode(sig)}`;
}

/** RFC 8030 Topic: <= 32 base64url chars, so a newer message replaces an undelivered older one. */
export async function topicForTag(tag) {
  return b64uEncode(await sha256(ENC.encode(tag))).slice(0, 32);
}

/**
 * Build one encrypted Web Push request. `jwtCache` (Map audience -> jwt) lets a cron tick sign once per
 * push service instead of once per subscription. Returns { url, init } for fetch(); redirects are errors.
 */
export async function buildPushRequest(sub, payloadObj, vapid, { ttl, urgency = "normal", topic, nowSec, jwtCache } = {}) {
  const url = new URL(sub.endpoint);
  const body = await encryptWebPush(ENC.encode(JSON.stringify(payloadObj)), sub);
  const aud = url.origin;
  let jwt = jwtCache && jwtCache.get(aud);
  if (!jwt) {
    jwt = await buildVapidJwt(aud, vapid, nowSec);
    if (jwtCache) jwtCache.set(aud, jwt);
  }
  const headers = {
    "Content-Type": "application/octet-stream",
    "Content-Encoding": "aes128gcm",
    TTL: String(Math.max(0, Math.floor(ttl))),
    Urgency: urgency,
    Authorization: `vapid t=${jwt}, k=${vapid.publicB64u}`,
  };
  if (topic) headers.Topic = topic;
  return { url: url.href, init: { method: "POST", headers, body, redirect: "error" } };
}
