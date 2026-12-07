// Steer connection config and descriptor-safe, origin-bound secret custody for Herdr Desktop.
// - Non-secret settings live in `${appHome()}/steer.json`.
// - Bearer tokens are keyed by full normalized origin (scheme + host + explicit port).
// - Tokens live in the OS credential store (Secret Service on Linux, Keychain on macOS)
//   or in per-origin 0600 files inside verified 0700 `${appHome()}/data/steer/tokens/`.
// - All token reads, token writes, and keyring staging use descriptor-safe python3 helpers
//   (O_DIRECTORY | O_NOFOLLOW, fstat uid/mode checks, unlink-before-exec stdin FD).
// - Tokens are never written to mod source, shared(), shared.json, or CLI argv.

import { appHome, exec, home, readTextFile, window as appWindow, writeTextFile } from "herdr";

export const DEFAULT_POLL_MS = 8000;
export const DEFAULT_DEMO_URL = "http://127.0.0.1:8787";
export const KEYRING_SERVICE = "herdr-steer";

const CONTROL_CHAR_RE = /[\u0000-\u001F\u007F]/;
const TOKEN_SAFE_RE = /^[^\s\u0000-\u001F\u007F"'\\`]+$/;
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "::1", "[::1]"]);

// Pure-JS SHA-256 (FIPS 180-4) so origin keys are collision-resistant without Node built-ins.
const SHA256_K = [
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

function utf8Bytes(str) {
  const s = String(str);
  const out = [];
  for (let i = 0; i < s.length; i++) {
    let cp = s.charCodeAt(i);
    if (cp >= 0xd800 && cp <= 0xdbff && i + 1 < s.length) {
      const lo = s.charCodeAt(i + 1);
      if (lo >= 0xdc00 && lo <= 0xdfff) {
        cp = 0x10000 + ((cp - 0xd800) << 10) + (lo - 0xdc00);
        i += 1;
      } else {
        cp = 0xfffd;
      }
    } else if (cp >= 0xd800 && cp <= 0xdfff) {
      cp = 0xfffd;
    }
    if (cp <= 0x7f) {
      out.push(cp);
    } else if (cp <= 0x7ff) {
      out.push(0xc0 | (cp >> 6), 0x80 | (cp & 0x3f));
    } else if (cp <= 0xffff) {
      out.push(0xe0 | (cp >> 12), 0x80 | ((cp >> 6) & 0x3f), 0x80 | (cp & 0x3f));
    } else {
      out.push(
        0xf0 | (cp >> 18),
        0x80 | ((cp >> 12) & 0x3f),
        0x80 | ((cp >> 6) & 0x3f),
        0x80 | (cp & 0x3f),
      );
    }
  }
  return out;
}

export function sha256Hex(str) {
  const bytes = utf8Bytes(str);
  const bitLen = bytes.length * 8;
  bytes.push(0x80);
  while ((bytes.length % 64) !== 56) bytes.push(0);
  const hiLen = Math.floor(bitLen / 0x100000000);
  const loLen = bitLen >>> 0;
  bytes.push(
    (hiLen >>> 24) & 0xff, (hiLen >>> 16) & 0xff, (hiLen >>> 8) & 0xff, hiLen & 0xff,
    (loLen >>> 24) & 0xff, (loLen >>> 16) & 0xff, (loLen >>> 8) & 0xff, loLen & 0xff,
  );
  let h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
  let h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
  const w = new Uint32Array(64);
  for (let i = 0; i < bytes.length; i += 64) {
    for (let j = 0; j < 16; j++) {
      const o = i + j * 4;
      w[j] = ((bytes[o] << 24) | (bytes[o + 1] << 16) | (bytes[o + 2] << 8) | bytes[o + 3]) >>> 0;
    }
    for (let j = 16; j < 64; j++) {
      const s0 = ((w[j - 15] >>> 7) | (w[j - 15] << 25)) ^ ((w[j - 15] >>> 18) | (w[j - 15] << 14)) ^ (w[j - 15] >>> 3);
      const s1 = ((w[j - 2] >>> 17) | (w[j - 2] << 15)) ^ ((w[j - 2] >>> 19) | (w[j - 2] << 13)) ^ (w[j - 2] >>> 10);
      w[j] = (w[j - 16] + s0 + w[j - 7] + s1) >>> 0;
    }
    let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
    for (let j = 0; j < 64; j++) {
      const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
      const ch = (e & f) ^ (~e & g);
      const t1 = (h + S1 + ch + SHA256_K[j] + w[j]) >>> 0;
      const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const t2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
  }
  return [h0, h1, h2, h3, h4, h5, h6, h7].map((v) => v.toString(16).padStart(8, "0")).join("");
}

// Descriptor-safe Python 3 helpers invoked directly via exec("python3", ["-c", SCRIPT, ...]).
// Zero shell interpolation, zero secrets in argv, O_NOFOLLOW + fstat uid/mode checks everywhere.
export const PY_READ_TOKEN_FILE = `
import os, stat, sys
target = os.path.abspath(sys.argv[1])
parent, leaf = os.path.split(target)
if not leaf or leaf in (".", "..") or os.sep in leaf:
    sys.exit(2)
euid = os.geteuid()
dflags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
fflags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
dfd = os.open(parent, dflags)
try:
    dst = os.fstat(dfd)
    if not stat.S_ISDIR(dst.st_mode) or dst.st_uid != euid or (dst.st_mode & 0o022) != 0:
        sys.exit(3)
    fd = os.open(leaf, fflags, dir_fd=dfd)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or fst.st_uid != euid or (fst.st_mode & 0o077) != 0 or fst.st_size > 4096:
            sys.exit(4)
        raw = os.read(fd, 4097)
        if len(raw) > 4096:
            sys.exit(4)
        sys.stdout.write(raw.decode("utf-8").strip())
    finally:
        os.close(fd)
finally:
    os.close(dfd)
`;

export const PY_MAKE_STAGE_DIR = `
import os, secrets, stat, sys
base = os.path.abspath(sys.argv[1])
euid = os.geteuid()
dflags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
os.makedirs(base, mode=0o700, exist_ok=True)
cur = os.open(base, dflags)
try:
    st = os.fstat(cur)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != euid or (st.st_mode & 0o022) != 0:
        sys.exit(3)
    for idx, seg in enumerate(("data", "steer", "private")):
        try:
            os.mkdir(seg, 0o700, dir_fd=cur)
        except FileExistsError:
            pass
        nxt = os.open(seg, dflags, dir_fd=cur)
        os.close(cur)
        cur = nxt
        st = os.fstat(cur)
        mask = 0o022 if idx == 0 else 0o077
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != euid or (st.st_mode & mask) != 0:
            sys.exit(4)
    for _ in range(16):
        name = f"s-{secrets.token_hex(8)}"
        try:
            os.mkdir(name, 0o700, dir_fd=cur)
            sfd = os.open(name, dflags, dir_fd=cur)
            try:
                os.fchmod(sfd, 0o700)
                sst = os.fstat(sfd)
                if not stat.S_ISDIR(sst.st_mode) or sst.st_uid != euid or (sst.st_mode & 0o077) != 0:
                    sys.exit(4)
            finally:
                os.close(sfd)
            sys.stdout.write(os.path.join(base, "data", "steer", "private", name))
            sys.exit(0)
        except FileExistsError:
            continue
    sys.exit(5)
finally:
    os.close(cur)
`;

export const PY_FEED_STDIN_FROM_STAGE = `
import os, shutil, stat, subprocess, sys
stage_dir = os.path.abspath(sys.argv[1])
leaf = sys.argv[2]
max_bytes = int(sys.argv[3])
mode = sys.argv[4]
cmd_args = sys.argv[5:]
if not leaf or leaf in (".", "..") or os.sep in leaf:
    sys.exit(2)
euid = os.geteuid()
dflags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
fflags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
sfd = None
fd = None
rc = 1
try:
    sfd = os.open(stage_dir, dflags)
    sst = os.fstat(sfd)
    if not stat.S_ISDIR(sst.st_mode) or sst.st_uid != euid or (sst.st_mode & 0o077) != 0:
        sys.exit(3)
    fd = os.open(leaf, fflags, dir_fd=sfd)
    fst = os.fstat(fd)
    if not stat.S_ISREG(fst.st_mode) or fst.st_uid != euid or fst.st_size > max_bytes:
        sys.exit(4)
    os.unlink(leaf, dir_fd=sfd)
    if mode == "linux-clip":
        if shutil.which("wl-copy"):
            argv = ["wl-copy"]
        elif shutil.which("xclip"):
            argv = ["xclip", "-selection", "clipboard"]
        else:
            sys.exit(127)
    else:
        argv = cmd_args
    proc = subprocess.run(argv, stdin=fd, capture_output=True, check=False)
    rc = proc.returncode
finally:
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
    if sfd is not None:
        try:
            os.unlink(leaf, dir_fd=sfd)
        except OSError:
            pass
        try:
            os.close(sfd)
        except OSError:
            pass
    try:
        os.rmdir(stage_dir)
    except OSError:
        pass
sys.exit(rc)
`;

export const PY_INSTALL_PRIVATE_TOKEN = `
import os, secrets, stat, sys
app_home = os.path.abspath(sys.argv[1])
stage_dir = os.path.abspath(sys.argv[2])
stage_leaf = sys.argv[3]
target_leaf = sys.argv[4]
for nm in (stage_leaf, target_leaf):
    if not nm or nm in (".", "..") or os.sep in nm:
        sys.exit(2)
euid = os.geteuid()
dflags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
rflags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
wflags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
sfd = None
rfd = None
tdfd = None
tmp_name = None
try:
    sfd = os.open(stage_dir, dflags)
    sst = os.fstat(sfd)
    if not stat.S_ISDIR(sst.st_mode) or sst.st_uid != euid or (sst.st_mode & 0o077) != 0:
        sys.exit(3)
    rfd = os.open(stage_leaf, rflags, dir_fd=sfd)
    rst = os.fstat(rfd)
    if not stat.S_ISREG(rst.st_mode) or rst.st_uid != euid or rst.st_size > 4096:
        sys.exit(4)
    data = os.read(rfd, 4097)
    os.unlink(stage_leaf, dir_fd=sfd)
    os.close(rfd)
    rfd = None
    if len(data) > 4096:
        sys.exit(4)

    os.makedirs(app_home, mode=0o700, exist_ok=True)
    cur = os.open(app_home, dflags)
    try:
        st = os.fstat(cur)
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != euid or (st.st_mode & 0o022) != 0:
            sys.exit(5)
        for idx, seg in enumerate(("data", "steer", "tokens")):
            try:
                os.mkdir(seg, 0o700, dir_fd=cur)
            except FileExistsError:
                pass
            nxt = os.open(seg, dflags, dir_fd=cur)
            os.close(cur)
            cur = nxt
            st = os.fstat(cur)
            mask = 0o022 if idx == 0 else 0o077
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != euid or (st.st_mode & mask) != 0:
                sys.exit(6)
        tdfd = cur
        cur = None
    finally:
        if cur is not None:
            os.close(cur)

    try:
        existing = os.lstat(target_leaf, dir_fd=tdfd)
        if stat.S_ISLNK(existing.st_mode) or not stat.S_ISREG(existing.st_mode) or existing.st_uid != euid:
            sys.exit(7)
    except FileNotFoundError:
        pass

    tmp_name = f".tmp-{secrets.token_hex(8)}"
    wfd = os.open(tmp_name, wflags, 0o600, dir_fd=tdfd)
    try:
        os.fchmod(wfd, 0o600)
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(wfd, view[written:])
        os.fsync(wfd)
    finally:
        os.close(wfd)

    try:
        existing = os.lstat(target_leaf, dir_fd=tdfd)
        if stat.S_ISLNK(existing.st_mode) or not stat.S_ISREG(existing.st_mode) or existing.st_uid != euid:
            sys.exit(7)
    except FileNotFoundError:
        pass

    os.replace(tmp_name, target_leaf, src_dir_fd=tdfd, dst_dir_fd=tdfd)
    tmp_name = None
finally:
    if rfd is not None:
        try:
            os.close(rfd)
        except OSError:
            pass
    if tmp_name is not None and tdfd is not None:
        try:
            os.unlink(tmp_name, dir_fd=tdfd)
        except OSError:
            pass
    if tdfd is not None:
        try:
            os.close(tdfd)
        except OSError:
            pass
    if sfd is not None:
        try:
            os.unlink(stage_leaf, dir_fd=sfd)
        except OSError:
            pass
        try:
            os.close(sfd)
        except OSError:
            pass
    try:
        os.rmdir(stage_dir)
    except OSError:
        pass
`;

export const PY_CLEANUP_STAGE_DIR = `
import os, stat, sys
stage_dir = os.path.abspath(sys.argv[1])
leaf = sys.argv[2]
euid = os.geteuid()
dflags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
try:
    sfd = os.open(stage_dir, dflags)
    try:
        st = os.fstat(sfd)
        if stat.S_ISDIR(st.st_mode) and st.st_uid == euid and (st.st_mode & 0o077) == 0:
            if leaf and leaf not in (".", "..") and os.sep not in leaf:
                try:
                    os.unlink(leaf, dir_fd=sfd)
                except OSError:
                    pass
    finally:
        os.close(sfd)
    os.rmdir(stage_dir)
except OSError:
    pass
`;

export const PY_DELETE_PRIVATE_TOKEN = `
import os, stat, sys
app_home = os.path.abspath(sys.argv[1])
leaf = sys.argv[2]
if not leaf or leaf in (".", "..") or os.sep in leaf:
    sys.exit(0)
euid = os.geteuid()
dflags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
try:
    cur = os.open(app_home, dflags)
    try:
        for seg in ("data", "steer", "tokens"):
            nxt = os.open(seg, dflags, dir_fd=cur)
            os.close(cur)
            cur = nxt
        st = os.fstat(cur)
        if stat.S_ISDIR(st.st_mode) and st.st_uid == euid and (st.st_mode & 0o077) == 0:
            os.unlink(leaf, dir_fd=cur)
    finally:
        os.close(cur)
except OSError:
    pass
`;

export function detectPlatform() {
  try {
    const p = appWindow()?.platform;
    if (p === "macos" || p === "linux" || p === "windows") return p;
  } catch {
    // Fallback when running under `herdr-app check` (no live window).
  }
  return "linux";
}

export function isLoopbackHost(hostname) {
  const h = String(hostname || "").trim().toLowerCase();
  return LOOPBACK_HOSTS.has(h);
}

/**
 * Validate and normalize a Steer server URL.
 * Allows https:// to any valid host, or http:// strictly to loopback hosts.
 * Refuses cleartext http:// to non-loopback hosts, embedded credentials, or invalid schemes.
 */
export function validateServerUrl(raw) {
  const text = String(raw || "").trim();
  if (!text) return { ok: false, error: "Server URL is required." };
  if (CONTROL_CHAR_RE.test(text) || /\s/.test(text)) {
    return { ok: false, error: "Server URL must not contain spaces or control characters." };
  }
  let parsed;
  try {
    parsed = new URL(text);
  } catch {
    return { ok: false, error: "Enter a valid URL (for example https://steer.example.ts.net or http://127.0.0.1:8787)." };
  }
  if (parsed.username || parsed.password) {
    return { ok: false, error: "Do not embed credentials in the server URL." };
  }
  const proto = parsed.protocol.toLowerCase();
  if (proto === "https:") {
    if (!parsed.hostname) return { ok: false, error: "Server URL is missing a hostname." };
  } else if (proto === "http:") {
    if (!isLoopbackHost(parsed.hostname)) {
      return {
        ok: false,
        error: "Cleartext http:// is allowed only for loopback hosts (127.0.0.1, localhost, [::1]). Use https:// for remote servers.",
      };
    }
  } else {
    return { ok: false, error: "Only https:// (or loopback http://) URLs are supported." };
  }
  const normalized = parsed.origin + parsed.pathname.replace(/\/+$/, "");
  const explicitPort = parsed.port || (proto === "https:" ? "443" : "80");
  const origin = `${proto}//${parsed.host.toLowerCase()}`;
  const canonicalOrigin = `${proto}//${parsed.hostname.toLowerCase()}:${explicitPort}`;
  return {
    ok: true,
    url: normalized,
    origin,
    canonicalOrigin,
    host: parsed.host.toLowerCase(),
    hostname: parsed.hostname.toLowerCase(),
    port: explicitPort,
    protocol: proto,
    isLoopback: isLoopbackHost(parsed.hostname),
  };
}

export function validateTokenValue(raw) {
  const token = String(raw || "").trim();
  if (!token) return { ok: false, error: "Bearer token is required (or use local --demo mode)." };
  if (token.length < 8 || token.length > 1024) {
    return { ok: false, error: "Bearer token length looks invalid." };
  }
  if (!TOKEN_SAFE_RE.test(token)) {
    return { ok: false, error: "Bearer token must not contain spaces, quotes, backslashes, or control characters." };
  }
  return { ok: true, token };
}

export function scrubSecret(message, secret) {
  let out = String(message ?? "");
  if (secret && typeof secret === "string" && secret.length >= 4) {
    out = out.split(secret).join("[redacted]");
  }
  out = out.replace(/(Bearer\s+)[^\s"']+/gi, "$1[redacted]");
  return out.trim();
}

/**
 * Full-origin account key (scheme + hostname + explicit port + SHA-256 suffix).
 * Distinct schemes, hosts, or ports never share a keyring entry or token file.
 */
export function accountKeyForUrl(url) {
  const v = validateServerUrl(url);
  if (!v.ok) return null;
  const scheme = v.protocol.replace(":", "");
  const safeHost = v.hostname.replace(/[^a-z0-9.-]/gi, "_").slice(0, 48);
  const digest = sha256Hex(v.canonicalOrigin).slice(0, 16);
  return `${scheme}_${safeHost}_${v.port}_${digest}`;
}

export function expandHomePath(p) {
  const s = String(p || "").trim();
  if (!s) return "";
  if (s === "~") return home();
  if (s.startsWith("~/")) return `${home()}/${s.slice(2)}`;
  return s;
}

export function configFilePath() {
  return `${appHome()}/steer.json`;
}

export function tokenDirPath() {
  return `${appHome()}/data/steer/tokens`;
}

export function perOriginTokenLeaf(url) {
  const key = accountKeyForUrl(url);
  return key ? `${key}.token` : null;
}

export function perOriginTokenFilePath(url) {
  const leaf = perOriginTokenLeaf(url);
  return leaf ? `${tokenDirPath()}/${leaf}` : null;
}

export function clampPollMs(val) {
  const n = Number(val);
  if (!Number.isFinite(n) || n < 3000) return DEFAULT_POLL_MS;
  return Math.min(60000, Math.round(n));
}

export async function createStageDir() {
  const r = await exec("python3", ["-c", PY_MAKE_STAGE_DIR, appHome()]).catch(() => null);
  const dir = r?.code === 0 ? String(r.stdout || "").trim() : "";
  return dir || null;
}

export async function cleanupStageDir(stageDir, leaf = "payload") {
  if (!stageDir) return;
  await exec("python3", ["-c", PY_CLEANUP_STAGE_DIR, stageDir, leaf]).catch(() => null);
}

/**
 * Stage text into a fresh verified 0700 mkdtemp directory, unlink it while holding fd,
 * and pass that fd directly as stdin to the target subprocess (zero shell, zero argv secrets).
 */
export async function feedPayloadViaStdin(payload, { maxBytes = 4096, mode = "exec", argv = [] }) {
  const stageDir = await createStageDir();
  if (!stageDir) return { ok: false, code: -1, error: "Could not create verified 0700 staging directory." };
  const leaf = "payload";
  const stageFile = `${stageDir}/${leaf}`;
  let cleaned = false;
  try {
    await writeTextFile(stageFile, String(payload), null);
    const r = await exec("python3", ["-c", PY_FEED_STDIN_FROM_STAGE, stageDir, leaf, String(maxBytes), mode, ...argv]);
    if (r?.code === 0) {
      cleaned = true;
      return { ok: true, code: 0 };
    }
    return { ok: false, code: r?.code ?? 1, error: String(r?.stderr || r?.stdout || "").trim() };
  } catch (err) {
    return { ok: false, code: -1, error: String(err?.message ?? err) };
  } finally {
    if (!cleaned) await cleanupStageDir(stageDir, leaf);
  }
}

export async function loadConfig() {
  try {
    const raw = await readTextFile(configFilePath());
    if (!raw || !raw.trim()) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
    const v = validateServerUrl(parsed.url);
    if (!v.ok) return null;
    const rawOrigin = typeof parsed.token_origin === "string" ? parsed.token_origin.trim() : "";
    const tokOriginVal = rawOrigin ? validateServerUrl(rawOrigin) : null;
    return {
      url: v.url,
      origin: v.origin,
      canonicalOrigin: v.canonicalOrigin,
      demo: Boolean(parsed.demo) && v.isLoopback,
      poll_ms: clampPollMs(parsed.poll_ms),
      token_file: typeof parsed.token_file === "string" ? parsed.token_file.trim() : "",
      token_origin: tokOriginVal?.ok ? tokOriginVal.canonicalOrigin : "",
    };
  } catch {
    return null;
  }
}

export async function saveConfig({ url, demo = false, poll_ms = DEFAULT_POLL_MS, token_file = "", token_origin = "" }) {
  const v = validateServerUrl(url);
  if (!v.ok) return { ok: false, error: v.error };
  const payload = {
    url: v.url,
    demo: Boolean(demo) && v.isLoopback,
    poll_ms: clampPollMs(poll_ms),
  };
  const cleanFile = String(token_file || "").trim();
  if (cleanFile) {
    const ov = token_origin ? validateServerUrl(token_origin) : v;
    if (ov.ok && ov.canonicalOrigin === v.canonicalOrigin) {
      payload.token_file = cleanFile;
      payload.token_origin = v.canonicalOrigin;
    }
  }
  const path = configFilePath();
  let expected = null;
  try {
    const prev = await readTextFile(path);
    if (typeof prev === "string") expected = prev;
  } catch {
    expected = null;
  }
  await writeTextFile(path, `${JSON.stringify(payload, null, 2)}\n`, expected);
  return {
    ok: true,
    config: {
      ...payload,
      origin: v.origin,
      canonicalOrigin: v.canonicalOrigin,
      token_file: payload.token_file || "",
      token_origin: payload.token_origin || "",
    },
  };
}

export async function readKeyringToken(url) {
  const acct = accountKeyForUrl(url);
  if (!acct) return null;
  const os = detectPlatform();
  try {
    if (os === "macos") {
      const r = await exec("security", ["find-generic-password", "-s", KEYRING_SERVICE, "-a", acct, "-w"]);
      const tok = r?.code === 0 ? String(r.stdout || "").trim() : "";
      return tok && TOKEN_SAFE_RE.test(tok) ? tok : null;
    }
    if (os === "linux") {
      const r = await exec("secret-tool", ["lookup", "service", KEYRING_SERVICE, "account", acct]);
      const tok = r?.code === 0 ? String(r.stdout || "").trim() : "";
      return tok && TOKEN_SAFE_RE.test(tok) ? tok : null;
    }
  } catch {
    return null;
  }
  return null;
}

/**
 * Descriptor-safe token file read via python3 (O_DIRECTORY | O_NOFOLLOW, fstat uid + 0600 check).
 * Fails closed (returns null) on symlinks, group/world permissions, wrong owner, FIFOs, or >4096 bytes.
 */
export async function readTokenFile(filePath) {
  const resolved = expandHomePath(filePath);
  if (!resolved) return null;
  try {
    const r = await exec("python3", ["-c", PY_READ_TOKEN_FILE, resolved]);
    if (r?.code !== 0) return null;
    const tok = String(r.stdout || "").trim();
    return tok && TOKEN_SAFE_RE.test(tok) ? tok : null;
  } catch {
    return null;
  }
}

/**
 * Resolve bearer token strictly bound to config.url's normalized origin:
 * 1. Demo mode on loopback -> no token required.
 * 2. OS credential store keyed by full normalized origin.
 * 3. Per-origin 0600 file: `${appHome()}/data/steer/tokens/<origin-key>.token`.
 * 4. Explicit `config.token_file` ONLY when `config.token_origin` matches `config.url`'s origin.
 * No installation-wide path is ever probed implicitly for any host or loopback port.
 */
export async function resolveToken(config) {
  if (!config || !config.url) return { token: null, source: "none" };
  const uv = validateServerUrl(config.url);
  if (!uv.ok) return { token: null, source: "none" };
  if (config.demo && uv.isLoopback) {
    return { token: null, source: "demo" };
  }

  const fromKeyring = await readKeyringToken(uv.url);
  if (fromKeyring) return { token: fromKeyring, source: "keyring" };

  const candidates = [];
  const originPath = perOriginTokenFilePath(uv.url);
  if (originPath) candidates.push(originPath);

  if (config.token_file && config.token_origin) {
    const ov = validateServerUrl(config.token_origin);
    if (ov.ok && ov.canonicalOrigin === uv.canonicalOrigin) {
      candidates.push(config.token_file);
    }
  }

  const seen = new Set();
  for (const candidate of candidates) {
    const resolved = expandHomePath(candidate);
    if (!resolved || seen.has(resolved)) continue;
    seen.add(resolved);
    const tok = await readTokenFile(resolved);
    if (tok) return { token: tok, source: "file", path: resolved };
  }
  return { token: null, source: "none" };
}

async function storeTokenInKeyring(url, token) {
  const acct = accountKeyForUrl(url);
  if (!acct) return { ok: false, error: "Invalid server URL." };
  const os = detectPlatform();
  if (os !== "linux" && os !== "macos") {
    return { ok: false, error: "OS credential store not supported on this platform." };
  }

  const res = os === "macos"
    ? await feedPayloadViaStdin(
        `add-generic-password -U -s "${KEYRING_SERVICE}" -a "${acct}" -l "Herdr Steer (${acct})" -w "${token}"\n`,
        { maxBytes: 4096, mode: "exec", argv: ["security", "-i"] },
      )
    : await feedPayloadViaStdin(token, {
        maxBytes: 4096,
        mode: "exec",
        argv: ["secret-tool", "store", `--label=Herdr Steer (${acct})`, "service", KEYRING_SERVICE, "account", acct],
      });

  if (!res.ok) {
    return { ok: false, error: scrubSecret(res.error, token) || "Keyring store rejected token." };
  }
  const verified = await readKeyringToken(url);
  if (verified !== token) {
    return { ok: false, error: "Keyring did not retain the stored token." };
  }
  return { ok: true, source: "keyring" };
}

async function storeTokenInPrivateFile(url, token) {
  const targetLeaf = perOriginTokenLeaf(url);
  if (!targetLeaf) return { ok: false, error: "Invalid server URL." };
  const stageDir = await createStageDir();
  if (!stageDir) return { ok: false, error: "Could not create verified 0700 staging directory." };

  const stageLeaf = "payload";
  const stageFile = `${stageDir}/${stageLeaf}`;
  let cleaned = false;
  try {
    await writeTextFile(stageFile, `${token}\n`, null);
    const r = await exec("python3", ["-c", PY_INSTALL_PRIVATE_TOKEN, appHome(), stageDir, stageLeaf, targetLeaf]);
    if (r?.code !== 0) {
      return { ok: false, error: scrubSecret(r?.stderr || r?.stdout, token) || "Failed to write 0600 per-origin token file." };
    }
    cleaned = true;
    return { ok: true, source: "file", path: `${tokenDirPath()}/${targetLeaf}` };
  } catch (err) {
    return { ok: false, error: scrubSecret(err?.message ?? err, token) || "Failed to write 0600 per-origin token file." };
  } finally {
    if (!cleaned) await cleanupStageDir(stageDir, stageLeaf);
  }
}

/**
 * Save bearer token strictly bound to url's normalized origin using OS keyring first,
 * falling back to a per-origin 0600 file inside verified 0700 `${appHome()}/data/steer/tokens/`.
 * Never passes the token on any CLI argv and never touches shared().
 */
export async function saveToken(url, rawToken) {
  const tv = validateTokenValue(rawToken);
  if (!tv.ok) return tv;
  const uv = validateServerUrl(url);
  if (!uv.ok) return uv;

  const kr = await storeTokenInKeyring(uv.url, tv.token);
  if (kr.ok) return kr;
  return storeTokenInPrivateFile(uv.url, tv.token);
}

export async function clearStoredToken(url) {
  const acct = accountKeyForUrl(url);
  const leaf = perOriginTokenLeaf(url);
  if (!acct) return;
  const os = detectPlatform();
  if (os === "macos") {
    await exec("security", ["delete-generic-password", "-s", KEYRING_SERVICE, "-a", acct]).catch(() => null);
  } else if (os === "linux") {
    await exec("secret-tool", ["clear", "service", KEYRING_SERVICE, "account", acct]).catch(() => null);
  }
  if (leaf) {
    await exec("python3", ["-c", PY_DELETE_PRIVATE_TOKEN, appHome(), leaf]).catch(() => null);
  }
}
