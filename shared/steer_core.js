// Pure ES module shared by Steer PWA, Herdr Desktop mod, and Node tests.
// Zero DOM, zero GPUI, zero Node built-ins, zero TextEncoder/TextDecoder, zero globalThis mutations.

const MAX_FEED_SUMMARY_CHARS = 180;

function cleanSingleLine(raw) {
  return String(raw || "")
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/\[([^\]]{1,80})\]\((https?:\/\/[^\s)]+)\)/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/__([^_]+)__/g, "$1")
    .replace(/[\r\n\t]+/g, " ")
    .replace(/ {2,}/g, " ")
    .trim();
}

function truncateText(text, maxChars = MAX_FEED_SUMMARY_CHARS) {
  const s = String(text || "").trim();
  if (s.length <= maxChars) return s;
  return `${s.slice(0, Math.max(1, maxChars - 1)).trimEnd()}…`;
}

/**
 * Normalize action_meta into { unblocks, hint, steps[] }.
 */
export function normalizeActionMeta(raw) {
  const meta = (raw && typeof raw === "object" && !Array.isArray(raw)) ? raw : {};
  const unblocks = typeof meta.unblocks === "string" ? cleanSingleLine(meta.unblocks) : "";
  const hint = typeof meta.hint === "string" ? cleanSingleLine(meta.hint) : "";
  const steps = Array.isArray(meta.steps)
    ? meta.steps
        .filter((s) => typeof s === "string" && s.trim())
        .map((s) => cleanSingleLine(s))
    : [];
  return { unblocks, hint, steps };
}

/**
 * Extract fenced code blocks from Markdown text (body and/or context).
 * Returns [{ label, lang, code }].
 */
export function extractCopyBlocks(rawText, extraText = "") {
  const combined = [String(rawText || "").trim(), String(extraText || "").trim()]
    .filter(Boolean)
    .join("\n\n");
  if (!combined || !combined.includes("```")) return [];

  const lines = combined.split(/\r?\n/);
  const blocks = [];
  let inCode = false;
  let buf = [];
  let lang = "";
  let lastHeading = "";

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (trimmed.startsWith("```")) {
      if (inCode) {
        const code = buf.join("\n").trim();
        if (code) {
          const normLang = lang.toLowerCase();
          const label = (normLang === "copy" || !normLang) && lastHeading
            ? lastHeading
            : (normLang === "copy" ? "Copy" : (lang ? lang.toUpperCase() : "Snippet"));
          blocks.push({ label, lang: normLang || "text", code });
        }
        buf = [];
        lang = "";
        inCode = false;
      } else {
        inCode = true;
        lang = trimmed.slice(3).trim().split(/\s+/)[0] || "";
      }
      continue;
    }
    if (inCode) {
      buf.push(rawLine);
    } else {
      const m = trimmed.match(/^#{1,3}\s+(.+)$/);
      if (m) lastHeading = m[1].trim().slice(0, 28);
    }
  }
  return blocks;
}

function cleanInlineMd(raw) {
  return String(raw || "")
    .replace(/\[([^\]]{1,80})\]\((https?:\/\/[^\s)]+)\)/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/__([^_]+)__/g, "$1")
    .replace(/[\r\n\t]+/g, " ")
    .replace(/ {2,}/g, " ")
    .trim();
}

function codeBlockLabel(lang, lastHeading) {
  const normLang = String(lang || "").toLowerCase();
  if ((normLang === "copy" || !normLang) && lastHeading) return lastHeading;
  if (normLang === "copy") return "Copy";
  if (lang) return String(lang).toUpperCase();
  return "Snippet";
}

/**
 * Parse Markdown context into structured blocks matching deck_views.parse_context_blocks().
 * Emits:
 *   - { type: "heading", level: 1|2|3, text }
 *   - { type: "paragraph", text }
 *   - { type: "list", ordered: boolean, items: string[] }
 *   - { type: "code", label, lang, code }
 *   - { type: "quote", text }
 */
export function parseContextBlocks(raw) {
  const text = String(raw || "").trim();
  if (!text) return [];
  const blocks = [];
  const paraBuf = [];
  const quoteBuf = [];
  const listItems = [];
  let listOrdered = null;
  let inCode = false;
  let codeBuf = [];
  let codeLang = "";
  let lastHeading = "";

  const flushPara = () => {
    if (!paraBuf.length) return;
    const cleaned = cleanInlineMd(paraBuf.join(" "));
    if (cleaned) blocks.push({ type: "paragraph", text: cleaned });
    paraBuf.length = 0;
  };

  const flushQuote = () => {
    if (!quoteBuf.length) return;
    const body = quoteBuf.join("\n").trim();
    if (body) blocks.push({ type: "quote", text: body });
    quoteBuf.length = 0;
  };

  const flushList = () => {
    if (!listItems.length) {
      listOrdered = null;
      return;
    }
    blocks.push({ type: "list", ordered: Boolean(listOrdered), items: listItems.slice() });
    listItems.length = 0;
    listOrdered = null;
  };

  const flushAll = () => {
    flushPara();
    flushQuote();
    flushList();
  };

  for (const rawLine of text.split(/\r?\n/)) {
    const trimmed = rawLine.trim();
    if (trimmed.startsWith("```")) {
      if (inCode) {
        const code = codeBuf.join("\n").trim();
        if (code) {
          const normLang = codeLang.toLowerCase();
          blocks.push({
            type: "code",
            label: codeBlockLabel(codeLang, lastHeading),
            lang: normLang || "text",
            code,
          });
        }
        codeBuf = [];
        codeLang = "";
        inCode = false;
      } else {
        flushAll();
        inCode = true;
        codeLang = trimmed.slice(3).trim().split(/\s+/)[0] || "";
      }
      continue;
    }
    if (inCode) {
      codeBuf.push(rawLine);
      continue;
    }
    if (!trimmed || /^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      flushAll();
      continue;
    }
    const mh = trimmed.match(/^(#{1,6})\s+(.+)$/);
    if (mh) {
      flushAll();
      const level = Math.min(3, mh[1].length);
      const headingText = cleanInlineMd(mh[2]);
      if (headingText) {
        lastHeading = headingText.slice(0, 28);
        blocks.push({ type: "heading", level, text: headingText });
      }
      continue;
    }
    if (trimmed.startsWith(">")) {
      flushPara();
      flushList();
      quoteBuf.push(trimmed.replace(/^>\s?/, ""));
      continue;
    }
    const mu = trimmed.match(/^[-*+]\s+(.+)$/);
    if (mu) {
      flushPara();
      flushQuote();
      if (listOrdered === true) flushList();
      listOrdered = false;
      const itemText = cleanInlineMd(mu[1]);
      if (itemText) listItems.push(itemText);
      continue;
    }
    const mo = trimmed.match(/^\d+[.)]\s+(.+)$/);
    if (mo) {
      flushPara();
      flushQuote();
      if (listOrdered === false) flushList();
      listOrdered = true;
      const itemText = cleanInlineMd(mo[1]);
      if (itemText) listItems.push(itemText);
      continue;
    }
    flushQuote();
    flushList();
    paraBuf.push(trimmed);
  }

  if (inCode && codeBuf.length) {
    const code = codeBuf.join("\n").trim();
    if (code) {
      const normLang = codeLang.toLowerCase();
      blocks.push({
        type: "code",
        label: codeBlockLabel(codeLang, lastHeading),
        lang: normLang || "text",
        code,
      });
    }
  }
  flushAll();
  return blocks;
}

/**
 * Extract Markdown `> quote` draft-reply blocks for 1-tap Copy callouts.
 * Returns [{ label, text }].
 */
export function parseDraftQuotes(rawText) {
  const text = String(rawText || "");
  if (!text.includes(">")) return [];
  const lines = text.split(/\r?\n/);
  const quotes = [];
  let inCode = false;
  let lastHeading = "";
  let buf = [];

  const flush = () => {
    const body = buf.join("\n").trim();
    if (body) {
      quotes.push({ label: lastHeading || "Draft reply", text: body });
    }
    buf = [];
  };

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (trimmed.startsWith("```")) {
      if (buf.length) flush();
      inCode = !inCode;
      continue;
    }
    if (inCode) continue;
    if (trimmed.startsWith(">")) {
      buf.push(trimmed.replace(/^>\s?/, ""));
      continue;
    }
    if (buf.length) flush();
    const hm = trimmed.match(/^#{1,3}\s+(.+)$/);
    if (hm) lastHeading = hm[1].trim().slice(0, 32);
  }
  if (buf.length) flush();
  return quotes;
}

/**
 * Build a pre-deduped 1-line feed summary matching deck_views.py semantics.
 * Omits body when unblocks or subject already says it.
 */
export function buildFeedSummary(item) {
  if (!item || typeof item !== "object") return "";
  if (typeof item.feed_summary === "string" && item.feed_summary.trim()) {
    return item.feed_summary.trim();
  }
  const subject = cleanSingleLine(item.subject || "");
  const body = cleanSingleLine(item.body || "");
  const isAlert = Boolean(item.alert_meta && typeof item.alert_meta === "object" && !Array.isArray(item.alert_meta));

  if (isAlert) {
    const bdBody = cleanSingleLine(item.alert_meta?.breakdown?.body || "");
    if (bdBody) return truncateText(bdBody);
    return truncateText(body && body !== subject ? body : "");
  }

  if (item.kind === "action") {
    const am = normalizeActionMeta(item.action_meta);
    if (am.unblocks) return truncateText(am.unblocks);
    if (!body || body === subject || (am.steps.length > 0 && body === am.steps[0])) return "";
    return truncateText(body);
  }

  if (!body || body === subject) return "";
  return truncateText(body);
}

/**
 * Build normalized badge descriptors [{ kind, label, tone }] matching deck_views.py.
 */
export function cardBadges(item) {
  if (!item || typeof item !== "object") return [];
  if (Array.isArray(item.badges) && item.badges.length) return item.badges;

  const out = [];
  const isAlert = Boolean(item.alert_meta && typeof item.alert_meta === "object" && !Array.isArray(item.alert_meta));
  if (isAlert) {
    const sev = String(item.alert_meta?.severity || "watch").toLowerCase();
    const tone = sev === "urgent" ? "urgent" : (sev === "resolved" ? "resolved" : "watch");
    const label = sev === "urgent" ? "Urgent" : (sev === "resolved" ? "Resolved" : "Watch");
    out.push({ kind: "severity", label, tone });
    out.push({ kind: "primitive", label: "Alert", tone });
  } else if (item.kind === "action") {
    const am = normalizeActionMeta(item.action_meta);
    out.push({ kind: "primitive", label: "Action", tone: "action" });
    if (am.hint) out.push({ kind: "hint", label: am.hint, tone: "muted" });
  } else if (item.kind === "notice") {
    out.push({ kind: "primitive", label: "FYI", tone: "muted" });
  } else {
    out.push({ kind: "primitive", label: "Decision", tone: "decision" });
  }

  if (!isAlert && item.urgency === "urgent") {
    out.push({ kind: "urgency", label: "Urgent", tone: "urgent" });
  }
  const rev = Number(item.revision_count || 1);
  if (Number.isInteger(rev) && rev > 1) {
    out.push({ kind: "revision", label: `v${rev}`, tone: "muted" });
  }
  return out;
}

/**
 * Format a duration in seconds cleanly (e.g. "45s", "3m", "2h 15m", "3d").
 */
export function formatDuration(totalSeconds) {
  const sec = Math.max(0, Math.floor(Number(totalSeconds) || 0));
  if (sec < 60) return `${sec}s`;
  const mins = Math.floor(sec / 60);
  if (mins < 60) return `${mins}m`;
  const hrs = Math.floor(mins / 60);
  const remMins = mins % 60;
  if (hrs < 24) return remMins > 0 ? `${hrs}h ${remMins}m` : `${hrs}h`;
  const days = Math.floor(hrs / 24);
  return `${days}d`;
}

/**
 * Format relative age from an ISO timestamp string.
 */
export function formatAge(isoStr, nowMs = Date.now()) {
  if (!isoStr) return "";
  const ts = Date.parse(isoStr);
  if (!Number.isFinite(ts)) return "";
  const diffSec = Math.max(0, Math.floor((nowMs - ts) / 1000));
  if (diffSec < 60) return "just now";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  const days = Math.floor(hrs / 24);
  return `${days}d ago`;
}

/**
 * Strip internal wire prefixes ('steer: ', 'note: ') for display without mutating stored wire text.
 */
export function stripWirePrefix(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  if (/^(?:steer|note)$/i.test(s)) return "";
  return s.replace(/^(?:steer|note)\s*:\s*/i, "").trim();
}

/**
 * Format first-person reply receipt { actor_label, delivery_label, clean_text } matching deck_views.py.
 * Returns null when item.reply_text is empty.
 */
export function formatReplyReceipt(item) {
  if (!item || typeof item !== "object") return null;
  if (
    item.reply_receipt &&
    typeof item.reply_receipt === "object" &&
    typeof item.reply_receipt.actor_label === "string"
  ) {
    return item.reply_receipt;
  }
  const raw = String(item.reply_text || "").trim();
  if (!raw) return null;

  let actorLabel = "You replied";
  let cleanText = raw;

  if (/^(?:steer|note)\s*:/i.test(raw) || /^(?:steer|note)$/i.test(raw)) {
    actorLabel = "You replied";
    cleanText = stripWirePrefix(raw);
  } else {
    const mDone = raw.match(/^done(?:\s*:\s*([\s\S]*))?$/i);
    const mAck = raw.match(/^(?:acknowledged|ack|got it)(?:\s*:\s*([\s\S]*))?$/i);
    const mYes = raw.match(/^(?:yes|approve|approved)(?:\s*:\s*([\s\S]*))?$/i);
    const mNo = raw.match(/^(?:no|reject|rejected|decline|declined)(?:\s*:\s*([\s\S]*))?$/i);
    const mHold = raw.match(/^(?:hold|held)(?:\s*:\s*([\s\S]*))?$/i);
    const mOpt = raw.match(/^([A-Za-z]|\d{1,2})\s*:\s*([\s\S]+)$/);

    if (mDone) {
      actorLabel = "You marked Done";
      cleanText = (mDone[1] || "").trim();
    } else if (mAck) {
      actorLabel = "You acknowledged";
      cleanText = (mAck[1] || "").trim();
    } else if (mYes) {
      actorLabel = "You approved";
      cleanText = (mYes[1] || "").trim();
    } else if (mNo) {
      actorLabel = "You declined";
      cleanText = (mNo[1] || "").trim();
    } else if (mHold) {
      actorLabel = "You held";
      cleanText = (mHold[1] || "").trim();
    } else if (mOpt) {
      actorLabel = `You chose ${mOpt[1].toUpperCase()}`;
      cleanText = mOpt[2].trim();
    }
  }

  const status = String(item.status || "").trim().toLowerCase();
  const deliv = String(item.delivery_status || "").trim().toLowerCase();
  let deliveryLabel = "";
  if (status === "delivered" || deliv === "delivered") {
    deliveryLabel = "✓ Delivered";
  } else if (deliv === "uncertain") {
    deliveryLabel = "Delivery uncertain";
  } else if (status === "answered" || deliv === "queued" || deliv === "sending") {
    deliveryLabel = "Sending…";
  } else if (status === "held") {
    deliveryLabel = "Held";
  } else if (status === "expired") {
    deliveryLabel = "Expired";
  } else if (status) {
    deliveryLabel = status.charAt(0).toUpperCase() + status.slice(1);
  }

  return {
    actor_label: actorLabel,
    delivery_label: deliveryLabel,
    clean_text: cleanText,
  };
}

/**
 * Build a compact 1-line feed cue for Action cards (zero checkboxes, 2-tier disclosure).
 */
export function buildActionFeedCue(item) {
  const am = normalizeActionMeta(item?.action_meta);
  const stepCount = Number.isInteger(item?.step_count) ? item.step_count : am.steps.length;
  const copyBlocks = Array.isArray(item?.copy_blocks)
    ? item.copy_blocks
    : extractCopyBlocks(item?.body, item?.context);
  const hasCommands = typeof item?.has_commands === "boolean" ? item.has_commands : copyBlocks.length > 0;
  const hasContext = Boolean(String(item?.context || "").trim());
  const hasLinks = Array.isArray(item?.links) && item.links.some((lk) => lk && lk.url);
  const hasMedia = Boolean(item?.has_media || Number(item?.media_count || 0) > 0);
  const bodyClean = cleanSingleLine(item?.body || "");
  const subjectClean = cleanSingleLine(item?.subject || "");
  const hasHiddenBody = Boolean(am.unblocks && bodyClean && bodyClean !== am.unblocks && bodyClean !== subjectClean);
  const hasDetails = typeof item?.has_details === "boolean"
    ? item.has_details
    : (stepCount > 0 || hasCommands || hasContext || hasLinks || hasMedia || hasHiddenBody);

  if (!hasDetails) return "";
  const parts = [];
  if (stepCount > 0) parts.push(`${stepCount} ${stepCount === 1 ? "step" : "steps"}`);
  if (hasCommands) parts.push("Commands & details");
  else if (hasContext || hasLinks || hasMedia || hasHiddenBody) parts.push("Details");
  else if (stepCount > 0) parts.push("Details");
  return parts.join(" · ");
}

// ---- Slice 1: Waiting grouping, Catch me up, Quick Dump links, Quick-Steer, badge bus, triage keys.

/** Frozen null-prototype lookup table: API strings like "constructor" never hit Object.prototype. */
function lookupTable(entries) {
  return Object.freeze(Object.assign(Object.create(null), entries));
}

/** Own-property read only; inherited names ("toString", "__proto__", ...) resolve to undefined. */
function ownValue(obj, key) {
  return obj && typeof obj === "object" && Object.prototype.hasOwnProperty.call(obj, key) ? obj[key] : undefined;
}

/**
 * Group Waiting-on-agents rows by workspace owner, preserving first-seen order.
 */
export function groupWaitingByOwner(waiting) {
  const groups = [];
  const byOwner = new Map();
  for (const w of Array.isArray(waiting) ? waiting : []) {
    if (!w || typeof w !== "object") continue;
    const owner = String(w.owner || "").trim().toLowerCase() || "unknown";
    if (!byOwner.has(owner)) {
      const g = { owner, items: [] };
      byOwner.set(owner, g);
      groups.push(g);
    }
    byOwner.get(owner).items.push(w);
  }
  return groups;
}

/**
 * Catch me up button state for one workspace from /api/state catchup_cooldowns.
 */
export function catchupButtonState(owner, cooldowns, nowMs = Date.now()) {
  const key = String(owner || "").trim().toLowerCase();
  const until = ownValue(cooldowns, key);
  const untilMs = typeof until === "string" ? Date.parse(until) : NaN;
  if (Number.isFinite(untilMs) && untilMs > nowMs) {
    const requestedMs = untilMs - CATCHUP_COOLDOWN_MS;
    const age = formatAge(new Date(requestedMs).toISOString(), nowMs) || "now";
    return { cooling: true, until: String(until), label: `✓ Requested · ${age}` };
  }
  return { cooling: false, until: "", label: "↻ Catch me up" };
}

export const CATCHUP_COOLDOWN_MS = 300000;

const DUMP_URL_RE = /https?:\/\/[^\s<>"'`)\]]+/gi;
const DUMP_URL_TRAILING_RE = /[.,;:!?]+$/;
export const MAX_DUMP_LINKS = 8;

/**
 * Pull pasted http(s) URLs out of Quick Dump text into removable link chips.
 * Returns { text, links } where text has the URLs removed and whitespace tidied.
 */
export function extractDumpLinks(rawText, existingLinks = []) {
  const links = [];
  for (const lk of Array.isArray(existingLinks) ? existingLinks : []) {
    const s = String(lk || "").trim();
    if (s && !links.includes(s)) links.push(s);
  }
  const text = String(rawText ?? "");
  const kept = text.replace(DUMP_URL_RE, (match) => {
    const trail = (match.match(DUMP_URL_TRAILING_RE) || [""])[0];
    const url = trail ? match.slice(0, -trail.length) : match;
    if (links.length >= MAX_DUMP_LINKS && !links.includes(url)) return match;
    if (!links.includes(url)) links.push(url);
    return trail;
  });
  const tidy = kept
    .split("\n")
    .map((line) => line.replace(/[ \t]{2,}/g, " ").replace(/[ \t]+$/g, ""))
    .join("\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
  return { text: tidy, links };
}

export const STALE_DECISION_MS = 48 * 3600 * 1000;

/**
 * Decision cards open for >= 48h get a stale badge and a ↻ Refresh chip.
 */
export function isStaleDecision(item, nowMs = Date.now()) {
  if (!item || item.kind === "action" || item.kind === "notice" || item.alert_meta) return false;
  const ts = Date.parse(item.created_at || "");
  return Number.isFinite(ts) && nowMs - ts >= STALE_DECISION_MS;
}

/**
 * Quick-Steer chips on a Decision's Steer composer. Each chip either sends a fixed steer note
 * immediately (send: true) or prefills the composer (send: false) for the operator to finish.
 */
export function quickSteerChips(item) {
  const chips = [
    { id: "fresh", label: "↻ Still fresh?", note: "Still fresh? Re-check this against the latest state and resend if anything changed.", send: true },
    { id: "visual", label: "Show visual", note: "Show visual: resend this with a 390px visual (skill steer-visual).", send: true },
    { id: "second", label: "2nd opinion", note: "2nd opinion: get an independent review of this recommendation before I decide.", send: true },
  ];
  const opts = Array.isArray(item?.options) ? item.options : [];
  const rec = opts.find((o) => o && (o.recommended || /\brec(ommended)?\b/i.test(String(o.label || "")))) || opts[0];
  const recKey = rec && rec.key ? String(rec.key) : "";
  if (recKey) {
    chips.push({ id: "option-note", label: `${recKey} + note…`, note: `${recKey}, plus: `, send: false });
  }
  return chips;
}

export const BADGE_CODE_RE = /^[A-Z]{1,4}[0-9]{1,6}$/;
export const BADGE_KEY_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/i;
export const BADGE_FORBIDDEN_KEYS = new Set(["__proto__", "constructor", "prototype"]);
export const BADGE_PULSE_STATES = new Set(["waiting", "moving", "spinning", "stalled", "quota", "down", "clear"]);
export const BADGE_SYS_LEVELS = new Set(["ok", "warn", "crit"]);

function badgeKey(raw) {
  const key = String(raw ?? "").trim().toLowerCase();
  return BADGE_KEY_RE.test(key) && !BADGE_FORBIDDEN_KEYS.has(key) ? key : "";
}

function badgeCode(raw) {
  const code = typeof raw === "string" ? raw : "";
  return BADGE_CODE_RE.test(code) ? code : null;
}

function badgeCount(raw) {
  const n = Number(raw);
  return Number.isFinite(n) && n > 0 ? Math.min(Math.floor(n), 1000000) : 0;
}

function badgePulseState(raw) {
  const s = String(raw ?? "").trim().toLowerCase();
  if (BADGE_PULSE_STATES.has(s)) return s;
  const mapped = ownValue(PULSE_STATE_LABELS, s);
  return mapped ? mapped.toLowerCase() : "clear";
}

/**
 * Strict allowlist validator for anything published into shared("steer.badge").
 * Rebuilds the payload from scratch: only bounded counts, allowlisted enums,
 * slug-shaped owner/agent keys, and card-code-shaped topCode (else null) survive.
 */
export function sanitizeSteerBadge(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  const srcOwners = ownValue(src, "byOwner");
  const srcAgents = ownValue(src, "byAgent");
  const byOwner = Object.create(null);
  for (const k of srcOwners && typeof srcOwners === "object" ? Object.keys(srcOwners) : []) {
    const key = badgeKey(k);
    const o = ownValue(srcOwners, k);
    if (!key || !o || typeof o !== "object") continue;
    byOwner[key] = {
      open: badgeCount(o.open),
      urgent: badgeCount(o.urgent),
      actions: badgeCount(o.actions),
      pulseState: badgePulseState(o.pulseState),
    };
  }
  const byAgent = Object.create(null);
  for (const k of srcAgents && typeof srcAgents === "object" ? Object.keys(srcAgents) : []) {
    const key = badgeKey(k);
    const a = ownValue(srcAgents, k);
    if (!key || !a || typeof a !== "object") continue;
    byAgent[key] = { count: badgeCount(a.count), urgent: badgeCount(a.urgent), topCode: badgeCode(a.topCode) };
  }
  return {
    total: badgeCount(ownValue(src, "total")),
    urgent: badgeCount(ownValue(src, "urgent")),
    actions: badgeCount(ownValue(src, "actions")),
    sysLevel: BADGE_SYS_LEVELS.has(ownValue(src, "sysLevel")) ? ownValue(src, "sysLevel") : "ok",
    offline: ownValue(src, "offline") === true,
    byOwner,
    byAgent,
  };
}

/**
 * Non-secret badge payload for shared("steer.badge"): counts and validated codes only.
 * Never includes tokens, URLs, subjects, or card bodies (see sanitizeSteerBadge).
 */
export function buildSteerBadge({ items = [], parkedActions = [], sysLevel = "ok", offline = false, pulse = null } = {}) {
  const open = Array.isArray(items) ? items.filter((i) => i && typeof i === "object") : [];
  const isUrgent = (i) => i.urgency === "urgent" || String(i.alert_meta?.severity || "").toLowerCase() === "urgent";
  const byOwner = Object.create(null);
  const byAgent = Object.create(null);
  const ownerRow = (key) => byOwner[key] || (byOwner[key] = { open: 0, urgent: 0, actions: 0, pulseState: "clear" });
  const pulseTeams = Array.isArray(pulse) ? pulse : (Array.isArray(pulse?.teams) ? pulse.teams : []);
  for (const i of open) {
    const owner = badgeKey(i.owner);
    if (owner) {
      const o = ownerRow(owner);
      o.open += 1;
      if (isUrgent(i)) o.urgent += 1;
      if (i.kind === "action") o.actions += 1;
    }
    const agentKey = badgeKey(i.target_agent);
    if (agentKey) {
      const a = byAgent[agentKey] || (byAgent[agentKey] = { count: 0, urgent: 0, topCode: null });
      const code = badgeCode(i.code);
      a.count += 1;
      if (isUrgent(i)) {
        if (!a.urgent && code) a.topCode = code;
        a.urgent += 1;
      }
      if (!a.topCode && code) a.topCode = code;
    }
  }
  for (const team of pulseTeams) {
    const owner = badgeKey(team?.id || team?.owner);
    if (!owner) continue;
    ownerRow(owner).pulseState = badgePulseState(team.state || team.status);
  }
  const parked = Array.isArray(parkedActions) ? parkedActions.length : 0;
  return sanitizeSteerBadge({
    total: open.length,
    urgent: open.filter(isUrgent).length,
    actions: open.filter((i) => i.kind === "action").length + parked,
    sysLevel,
    offline: Boolean(offline),
    byOwner,
    byAgent,
  });
}

const TRIAGE_KEYS = lookupTable({
  j: "next", k: "prev", arrowdown: "next", arrowup: "prev",
  y: "yes", n: "no", d: "done", g: "ack", r: "reply", s: "snooze",
  p: "park", f: "fix", u: "undo", tab: "shelf", escape: "back", enter: "open",
});

/**
 * Map a key press to a triage command. Returns null while a text input has focus
 * (except Escape) or for modifier chords, so typing never fires shortcuts.
 */
export function triageCommandForKey(rawKey, { inTextInput = false, modifiers = null } = {}) {
  const key = String(rawKey || "").toLowerCase();
  if (!key) return null;
  if (inTextInput) return key === "escape" ? { cmd: "back" } : null;
  if (modifiers && (modifiers.control || modifiers.platform || modifiers.alt || modifiers.ctrl || modifiers.meta)) return null;
  if (/^[1-9]$/.test(key)) return { cmd: "option", index: Number(key) - 1 };
  if (key === "a" || key === "b" || key === "c") return { cmd: "option", key: key.toUpperCase() };
  const cmd = ownValue(TRIAGE_KEYS, key);
  return cmd ? { cmd } : null;
}

/**
 * Next Balance Deck card id without repeats until every card has been seen.
 * `rand` is injectable for deterministic tests. Returns { id, seen }.
 */
export function nextBalanceCardId(cardIds, seenIds = [], rand = Math.random) {
  const ids = (Array.isArray(cardIds) ? cardIds : []).map((x) => String(x || "")).filter(Boolean);
  if (!ids.length) return { id: "", seen: [] };
  let seen = (Array.isArray(seenIds) ? seenIds : []).filter((x) => ids.includes(x));
  let pool = ids.filter((x) => !seen.includes(x));
  if (!pool.length) {
    const last = seen[seen.length - 1];
    seen = [];
    pool = ids.length > 1 ? ids.filter((x) => x !== last) : ids;
  }
  const r = Number(rand());
  const idx = Math.min(pool.length - 1, Math.max(0, Math.floor((Number.isFinite(r) ? r : 0) * pool.length)));
  const id = pool[idx];
  return { id, seen: [...seen, id] };
}

const CARD_CODE_RE = /^[A-Z]{1,3}[1-9][0-9]{0,5}$/;

export function isCardCode(raw) {
  return CARD_CODE_RE.test(String(raw || ""));
}

const PULSE_STATE_LABELS = lookupTable({
  waiting_on_you: "Waiting",
  waiting: "Waiting",
  moving: "Moving",
  working: "Moving",
  spinning: "Spinning",
  stalled: "Stalled",
  quota: "Quota",
  down: "Down",
  clear: "Clear",
  idle: "Clear",
});

/**
 * Daily Pulse chip label + tone for a team's pulse state.
 */
export function pulseChip(row) {
  const state = String(row?.state || "").toLowerCase();
  const label = ownValue(PULSE_STATE_LABELS, state) || "Clear";
  const tone = label === "Waiting" ? "decision"
    : label === "Moving" ? "action"
      : (label === "Stalled" || label === "Down") ? "urgent"
        : (label === "Spinning" || label === "Quota") ? "watch"
          : "muted";
  return { owner: String(row?.owner || ""), label, tone };
}
