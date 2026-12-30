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

/* 4-axis Risk Strip (`steer ask --risk`), mirroring steer_validate.RISK_AXES: values run low -> med -> high. */
export const RISK_AXES = Object.freeze([
  ["undo", "Undo", ["easy", "hard", "none"]],
  ["blast", "Blast", ["local", "team", "public"]],
  ["prod", "Prod", ["no", "staging", "live"]],
  ["deps", "Deps", ["none", "few", "many"]],
]);
const RISK_LEVELS = ["low", "med", "high"];

/**
 * Find the first canonical `## Risk` block (exactly the four axes, valid values, any order) outside fences.
 * Returns { axes: [{ key, label, value, level }], restContext } with the block removed, or null so a card
 * without one (or with a prose `## Risk` section) renders exactly as before.
 */
export function parseRiskStrip(context) {
  const lines = String(context || "").split(/\r?\n/);
  let inCode = false;
  for (let i = 0; i < lines.length; i++) {
    const head = lines[i].trim();
    if (head.startsWith("```")) { inCode = !inCode; continue; }
    if (inCode || !/^##\s+risk\s*$/i.test(head)) continue;
    let j = i + 1;
    while (j < lines.length && !lines[j].trim()) j++;
    const found = {};
    for (; j < lines.length; j++) {
      const t = lines[j].trim();
      if (!t || t.startsWith("#") || t.startsWith("```")) break;
      const m = t.match(/^[-*]\s+(undo|blast|prod|deps)\s*:\s*(\S+)$/i);
      const key = m ? m[1].toLowerCase() : "";
      if (!m || found[key]) return null;
      found[key] = m[2].toLowerCase();
    }
    const axes = [];
    for (const [key, label, values] of RISK_AXES) {
      const idx = values.indexOf(found[key]);
      if (idx < 0) return null;
      axes.push({ key, label, value: found[key], level: RISK_LEVELS[idx] });
    }
    while (j < lines.length && !lines[j].trim()) j++;
    const restContext = lines.slice(0, i).concat(lines.slice(j)).join("\n").trim();
    return { axes, restContext };
  }
  return null;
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
 * Group Waiting-on-agents rows by workspace owner, preserving first-seen order. With `workspaces`
 * the System team's group is pinned first and tagged `isSystem`; the rest keep first-seen order.
 */
export function groupWaitingByOwner(waiting, { workspaces = [] } = {}) {
  const groups = [];
  const byOwner = new Map();
  for (const w of Array.isArray(waiting) ? waiting : []) {
    if (!w || typeof w !== "object") continue;
    const owner = String(w.owner || "") || "unknown";  // exact: `Ops` and `ops` are two groups, never one
    if (!byOwner.has(owner)) {
      const g = { owner, items: [] };
      byOwner.set(owner, g);
      groups.push(g);
    }
    byOwner.get(owner).items.push(w);
  }
  return pinSystemFirst(groups, workspaces);
}

/**
 * Catch me up button state for one workspace from /api/state catchup_cooldowns.
 */
export function catchupButtonState(owner, cooldowns, nowMs = Date.now()) {
  const key = String(owner || "");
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

// ---- Quick-Steer intents, review escalation and provider marks ----
// Pure and DOM-free: the PWA and the Herdr mod render the same five intents, the same review stage and the
// same provider marks from these helpers. Every SVG string below is fixed markup chosen by an allowlisted key;
// no caller-supplied text is ever placed inside it.

/** The three model families a review can be sent to, in rotation order. */
export const REVIEW_PROVIDERS = Object.freeze(["claude", "codex", "gemini"]);
export const REVIEW_INTENTS = Object.freeze(["second_opinion", "stress_test"]);
/** Allowlisted /api/decide `target_provider` values. */
export const TARGET_PROVIDERS = Object.freeze(["auto", "claude", "codex", "gemini", "all"]);

// Five 12px monochrome stroke shapes on a 24-unit grid, one per intent (stroke 2.1, round caps and joins).
export const INTENT_ICONS = Object.freeze(lookupTable({
  freshness: '<path d="M20 12a8 8 0 1 1-2.34-5.66L20 8.5"/><path d="M20 3.5v5h-5"/>',
  visual: '<rect x="3" y="4.5" width="18" height="15" rx="2.5"/><path d="M3.5 17l5.5-5.5 4.5 4.5 2.5-2.5 4.5 4.5"/><circle cx="16" cy="9" r="1.2"/>',
  second_opinion: '<circle cx="8.75" cy="12" r="5.75"/><circle cx="15.25" cy="12" r="5.75"/>',
  stress_test: '<path d="M2.5 12.5h4.5l2.5-6.5 4.5 12 2.5-5.5h5"/>',
  steer: '<path d="M4 20l1.2-4.6L15.6 5a2.1 2.1 0 0 1 3 3L8.2 18.4 4 20z"/><path d="M13.6 7l3.4 3.4"/>',
}));

const INTENT_WORDS = lookupTable({
  freshness: "Freshness", visual: "Visual", second_opinion: "2nd opinion", stress_test: "Stress-test",
  steer: "Steer", decision: "Decision",
});

/**
 * { key, word, icon } for a stored decision intent. `icon` is the INTENT_ICONS key, or "" for intents that
 * stay word-only (Decision). Unknown or missing intents read as Steer, the operator's own words.
 */
export function intentMeta(intent) {
  const key = typeof intent === "string" && ownValue(INTENT_WORDS, intent) ? intent : "steer";
  return { key, word: ownValue(INTENT_WORDS, key), icon: ownValue(INTENT_ICONS, key) ? key : "" };
}

/** `<svg>` markup for an intent shape (12px by CSS), or "" for an unknown key. Decorative: the word labels it. */
export function intentIconSvg(intent, cls = "intent-g") {
  const body = typeof intent === "string" ? ownValue(INTENT_ICONS, intent) : "";
  const klass = /^[a-z][a-z0-9 -]{0,40}$/.test(cls) ? cls : "intent-g";
  return body
    ? `<svg class="${klass}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`
    : "";
}

// Monochrome (currentColor) versions of the Capacity tiles' provider shapes.
const PROVIDER_MARK_BODIES = lookupTable({
  claude: '<path d="M12 2.5v19M4.2 7.2l15.6 9.6M19.8 7.2L4.2 16.8" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>',
  codex: '<polygon points="12,2.8 19.8,7.3 19.8,16.7 12,21.2 4.2,16.7 4.2,7.3" stroke="currentColor" stroke-width="2.1" stroke-linejoin="round"/><circle cx="12" cy="12" r="3" stroke="currentColor" stroke-width="2"/>',
  gemini: '<path d="M12 2.5C13.1 8.1 15.9 10.9 21.5 12C15.9 13.1 13.1 15.9 12 21.5C10.9 15.9 8.1 13.1 2.5 12C8.1 10.9 10.9 8.1 12 2.5Z" fill="currentColor"/>',
  agy: '<circle cx="12" cy="12" r="7" stroke="currentColor" stroke-width="2"/>',
  jev: '<path d="M12 3L19.5 6.8V12.5C19.5 16.8 16.3 19.9 12 21.2C7.7 19.9 4.5 16.8 4.5 12.5V6.8L12 3Z" stroke="currentColor" stroke-width="2.1" stroke-linejoin="round"/>',
});
export const PROVIDER_MARK_LABELS = Object.freeze(lookupTable({
  claude: "Claude", codex: "Codex", gemini: "Gemini", agy: "Antigravity", jev: "Jev",
}));
const MODEL_ID_RE = /^[a-z0-9][a-z0-9._:-]{0,63}$/;
export const PROVIDER_MARK_COLORS = Object.freeze(lookupTable({
  claude: "#D97757", codex: "#10A37F", gemini: "#4285F4", jev: "#248F88",
}));

function modelProviderKey(model) {
  if (!MODEL_ID_RE.test(model)) return "";
  if (/^(?:claude|opus|sonnet|fable|haiku)(?:-|$)/.test(model)) return "claude";
  if (model.startsWith("gpt") || model.startsWith("codex") || /^o[134]/.test(model)) return "codex";
  if (model.startsWith("gemini")) return "gemini";
  return "";
}

/**
 * { name, effort } read from a model id's own shape, with no per-model table, so a new codename needs no
 * change here: "gemini-4-neon-high" is Neon 4 + high, "gpt-6.2-sol" is Sol 6.2, "claude-opus-5-6" is Opus 5.6.
 * An id with no name in it takes the provider's ("gpt-5.4" is Codex 5.4, "o3-mini" is Codex); an unknown id gives "".
 */
export function modelParts(model) {
  const key = typeof model === "string" ? modelProviderKey(model) : "";
  if (!key) return { name: "", effort: "" };
  // "gpt-5.1-codex-max" is a model of that name, not a reasoning level.
  const tail = model.endsWith("codex-max") ? null : /-(minimal|low|medium|high|xhigh|max)$/.exec(model);
  const rest = (tail ? model.slice(0, tail.index) : model)
    .replace(/^(?:claude|gpt|codex|gemini|o\d.*)(?:-|$)/, "").replace(/(\d)-(\d{1,2})(?=-|$)/, "$1.$2");
  // Claude ids carry the version among the words; the others lead with it, so it moves behind the name.
  const version = key === "claude" ? "" : /^\d{1,2}(?:\.\d{1,2})?(?=-|$)/.exec(rest)?.[0] || "";
  const name = rest.split("-")
    .filter((w) => /^(?!(?:preview|latest|exp)$)[a-z]+$/.test(w) || (key === "claude" && /^\d{1,2}(?:\.\d{1,2})?$/.test(w)))
    .map((w) => w[0].toUpperCase() + w.slice(1)).join(" ");
  const word = /[a-z]/i.test(name) ? name : ownValue(PROVIDER_MARK_LABELS, key);
  return { name: version ? `${word} ${version}` : word, effort: tail ? tail[1] : "" };
}

// Recorded reasoning effort: [chip word, spoken word]. Anything else is not shown.
const EFFORT_WORDS = lookupTable({
  minimal: ["Minimal", "minimal"], low: ["Low", "low"], medium: ["Medium", "medium"],
  high: ["High", "high"], xhigh: ["X-High", "extra high"], max: ["Max", "max"],
});

/**
 * The one model mark, on every surface: provider key, the model's name, and an `effort` chip word. A recorded
 * effort wins over the one in the model id. An Antigravity turn on a known model takes that model's mark.
 * Provider-only card and reply rows keep their legacy mono marks. `showEffort: false` (an agent row, where the
 * question is which model runs) leaves the reasoning level out of the chip and the label.
 */
export function providerMark(row, { live = false, showLegacy = true, showEffort = true } = {}) {
  if (!row || typeof row !== "object") return null;
  const rawModel = ownValue(row, "model");
  const model = typeof rawModel === "string" && MODEL_ID_RE.test(rawModel) ? rawModel : "";
  const explicit = ownValue(row, "provider");
  const modelKey = modelProviderKey(model);
  const key = live ? fleetProviderKey(row)
    : (ownValue(PROVIDER_MARK_LABELS, explicit) && !(explicit === "agy" && modelKey) ? explicit : modelKey);
  if (key === "shell") return null;
  if (key === "agy" || (!key && (model || rawModel === null))) {
    return { key: "agy", label: model ? `Model not recorded (${model})` : "Model not recorded", word: live ? "Antigravity" : "", color: "" };
  }
  if (!key || (!live && !model && !showLegacy)) return null;
  const name = ownValue(PROVIDER_MARK_LABELS, key);
  const parts = modelKey === key ? modelParts(model) : { name: "", effort: "" };
  const word = model ? parts.name || name : live ? name : "";
  const rawEffort = ownValue(row, "effort");
  const [effort, spoken] = (showEffort && model && ((typeof rawEffort === "string" && ownValue(EFFORT_WORDS, rawEffort)) || ownValue(EFFORT_WORDS, parts.effort))) || ["", ""];
  return {
    key, label: `${word && !word.startsWith(name) ? `${name} ${word}` : word || name}${model ? ` (${model})` : ""}${spoken ? `, ${spoken} reasoning` : ""}`, word, effort,
    color: word ? ownValue(PROVIDER_MARK_COLORS, key) || "" : "",
  };
}

export function providerMarkSvg(key, cls = "prov-mark", mark = null) {
  const body = typeof key === "string" ? ownValue(PROVIDER_MARK_BODIES, key) : "";
  const klass = /^[a-z][a-z0-9 -]{0,40}$/.test(cls) ? cls : "prov-mark";
  const name = body ? ownValue(PROVIDER_MARK_LABELS, key) : "";
  const ink = mark?.color && ownValue(PROVIDER_MARK_COLORS, key);
  const tone = ink ? ` style="--provider-ink:${ink}"` : "";
  const a11y = mark ? 'aria-hidden="true"' : `role="img" aria-label="${name}"`;
  return body ? `<svg class="${klass}" viewBox="0 0 24 24" fill="none"${tone} ${a11y}>${ink ? body.replaceAll("currentColor", ink) : body}</svg>` : "";
}

function reviewFamily(row) {
  const mark = providerMark(row);
  return mark && REVIEW_PROVIDERS.includes(mark.key) ? mark.key : "";
}

/**
 * The card, then its ancestors: parent_code (else folded_into) looked up in item.thread. Sibling branches
 * are never on this path. Bounded and cycle-safe.
 */
export function reviewAncestorChain(item) {
  if (!item || typeof item !== "object") return [];
  const byCode = new Map();
  for (const e of Array.isArray(item.thread) ? item.thread : []) {
    const c = e && typeof e === "object" ? String(e.code || "").toUpperCase() : "";
    if (c && !byCode.has(c)) byCode.set(c, e);
  }
  const chain = [];
  const seen = new Set();
  // The card's own thread entry fills in what the card object lacks (e.g. a stored intent on a closed card).
  const self = byCode.get(String(item.code || "").toUpperCase());
  let cur = self ? { ...self, ...item } : item;
  for (let i = 0; cur && i < 26; i += 1) {
    const code = String(cur.code || "").toUpperCase();
    if (code && seen.has(code)) break;
    if (code) seen.add(code);
    chain.push(cur);
    const up = String(cur.parent_code || cur.folded_into || "").toUpperCase();
    cur = up ? byCode.get(up) : null;
  }
  return chain;
}

/**
 * How far a card's review has escalated: 0 (no review yet), 1 (a 2nd opinion is on the path) or 2 (a
 * stress-test is on the path). Reads only the server-stored decision_intent on the ancestor chain; the
 * server clears it on Undo, so an undone tap never advances the stage.
 */
export function reviewEscalationStage(item) {
  const intents = reviewAncestorChain(item).map((r) => String(r.decision_intent || ""));
  if (intents.includes("stress_test")) return 2;
  return intents.includes("second_opinion") ? 1 : 0;
}

/**
 * Default model family for a review tap. Stage 0: the first family that did not write the latest card
 * (Claude when unknown). Stage 1+: the first family not yet seen on the chain (writers and earlier review
 * targets), so three turns rotate through all three families; else again one that did not write the latest.
 */
export function defaultReviewProvider(item, stage = reviewEscalationStage(item)) {
  const latest = reviewFamily(item);
  const fallback = REVIEW_PROVIDERS.find((p) => p !== latest) || REVIEW_PROVIDERS[0];
  if (!(stage >= 1)) return fallback;
  const seen = new Set();
  for (const r of reviewAncestorChain(item)) {
    seen.add(reviewFamily(r));
    if (REVIEW_INTENTS.includes(r.decision_intent) && REVIEW_PROVIDERS.includes(r.target_provider)) seen.add(r.target_provider);
  }
  return REVIEW_PROVIDERS.find((p) => !seen.has(p)) || fallback;
}

/** "Claude" / "Codex" / "Gemini" / "all 3" for a target_provider, "" otherwise. */
export function reviewProviderLabel(key) {
  if (key === "all") return "all 3";
  return REVIEW_PROVIDERS.includes(key) ? ownValue(PROVIDER_MARK_LABELS, key) : "";
}

/**
 * The four send chips of a review's Refine… composer: Claude | Codex | Gemini | All 3. `isDefault` marks the
 * server-equivalent default (outlined); `mark` is the providerMarkSvg key ("" for All 3).
 */
export function reviewProviderChips(defaultProvider = "claude") {
  const def = REVIEW_PROVIDERS.includes(defaultProvider) ? defaultProvider : "claude";
  return [
    ...REVIEW_PROVIDERS.map((p) => ({ provider: p, label: ownValue(PROVIDER_MARK_LABELS, p), mark: p, isDefault: p === def, title: "" })),
    { provider: "all", label: "All 3", mark: "", isDefault: false, title: "3-way shootout" },
  ];
}

/** The 12s Undo copy for a decide tap: "2nd opinion from Claude…", "Freshness check sent to Ops", or "". */
export function intentUndoSummary(intent, { provider = "", team = "" } = {}) {
  const who = String(team || "").replace(/\s+/g, " ").trim().slice(0, 40) || "the team";
  if (REVIEW_INTENTS.includes(intent)) {
    const lbl = reviewProviderLabel(provider);
    return `${intentMeta(intent).word}${lbl ? ` from ${lbl}` : ""}…`;
  }
  if (intent === "freshness") return `Freshness check sent to ${who}`;
  if (intent === "visual") return `Visual requested from ${who}`;
  return "";
}

const THEME_SLUG_RE = /^[a-z][a-z0-9-]{0,23}$/;

/** The Show visual note; names the operator's active theme / scheme when both are known slugs. */
export function showVisualNote(theme = "", scheme = "") {
  const t = THEME_SLUG_RE.test(String(theme)) && THEME_SLUG_RE.test(String(scheme)) ? `active theme: ${theme} / ${scheme}; ` : "";
  return `Show visual: use skill steer-visual to send a real visual, UI screenshot, or native 390px diagram for this so I can see it clearly (${t}use var(--steer-*) tokens)`;
}

export const FRESHNESS_NOTE = "Still fresh? Refresh this card against live state and send an updated card with a clear rec.";

/**
 * Quick-Steer chips on a Decision's Steer composer, in strip order. Each chip carries its decision `intent`
 * (and so its INTENT_ICONS shape). A send chip posts at once with its `note`; a fill chip (send: false)
 * prefills the composer. Slot 3 follows the review stage: "2nd opinion" -> "Stress-test" -> omitted. A
 * review chip sends no note of its own (the server writes the review instructions) and carries its default
 * `provider`. opts.theme / opts.scheme tune the Show visual note.
 */
export function quickSteerChips(item, { theme = "", scheme = "" } = {}) {
  const chips = [
    { id: "fresh", intent: "freshness", label: "Still fresh?", note: FRESHNESS_NOTE, send: true },
    { id: "visual", intent: "visual", label: "Show visual", note: showVisualNote(theme, scheme), send: true },
  ];
  const stage = reviewEscalationStage(item);
  if (stage < 2) {
    const intent = stage === 0 ? "second_opinion" : "stress_test";
    chips.push({
      id: stage === 0 ? "second" : "stress", intent, label: intentMeta(intent).word, note: "", send: true,
      review: true, provider: defaultReviewProvider(item, stage),
    });
  }
  const opts = Array.isArray(item?.options) ? item.options : [];
  const rec = opts.find((o) => o && (o.recommended || /\brec(ommended)?\b/i.test(String(o.label || "")))) || opts[0];
  const recKey = rec && rec.key ? String(rec.key) : "";
  if (recKey) {
    chips.push({ id: "option-note", intent: "steer", label: `${recKey} + note…`, note: `${recKey} — `, send: false });
  }
  return chips;
}

/**
 * Thread meta for one turn. Agent turns: { author: "agent", mark, word } where word is "Decision" only on a
 * thread's root card with options. Operator turns (an answered card's reply): { author: "you", word, icon },
 * with "Chose A" for an option tap (the key letter is its glyph, so icon is "").
 */
export function threadTurnMeta(entry, { isRoot = false, operator = false } = {}) {
  const e = entry && typeof entry === "object" ? entry : {};
  if (!operator) {
    return { author: "agent", mark: providerMark(e), word: isRoot && e.has_options ? "Decision" : "" };
  }
  const intent = String(e.decision_intent || "");
  if (intent === "decision") {
    const key = /^([A-Z0-9]{1,3})\s*:/.exec(String(e.reply || ""));
    return { author: "you", word: key ? `Chose ${key[1]}` : "Decision", icon: "" };
  }
  const meta = intentMeta(intent);
  return { author: "you", word: meta.word, icon: meta.icon };
}

/** Thread turns shown before the "Show N earlier" fold. */
export const THREAD_VISIBLE_DEFAULT = 2;

/**
 * Detail Thread timeline, newest first. A turn is one card (plus your reply to it, which renders under that
 * card). `turns` is every turn newest first, each { entry, index, current } where index is its chronological
 * position (stable across expand/collapse, so surfaces key rows by it) and `current` marks the open card.
 * `recent` (the newest THREAD_VISIBLE_DEFAULT turns, stretched down to the open card `currentCode` so it never
 * hides) always shows; `earlier` (the rest, still newest first) sits under `toggle` ("Show N earlier" / "Hide
 * earlier") and shows only when `expanded`.
 *
 * Card codes match case-insensitively, as they do on the server: Detail holds the open row's code in its stored
 * spelling ("q1") while the thread lists every turn in capitals ("Q1"). `current` is the one place that
 * comparison is made, so surfaces read it and never compare the two spellings themselves. A thread is walked
 * inside one workspace (the server binds the open row's exact owner), so a code names one turn here.
 */
export function threadTimeline(thread, currentCode = "", expanded = false) {
  const list = (Array.isArray(thread) ? thread : []).filter((e) => e && typeof e === "object");
  const stamps = list.map((e) => Date.parse(e.created_at));
  const openCode = typeof currentCode === "string" ? currentCode.trim().toUpperCase() : "";
  const turns = list.map((entry, index) => ({
    entry, index, current: Boolean(openCode) && typeof entry.code === "string" && entry.code.trim().toUpperCase() === openCode,
  }));
  // The server sends turns oldest first; re-sort only when every stamp parses (ties keep server order).
  if (stamps.every(Number.isFinite)) turns.sort((a, b) => stamps[b.index] - stamps[a.index] || b.index - a.index);
  else turns.reverse();
  const cur = turns.findIndex((t) => t.current);
  const shown = Math.max(THREAD_VISIBLE_DEFAULT, cur + 1);
  const hiddenCount = Math.max(0, turns.length - shown);
  const open = Boolean(expanded) && hiddenCount > 0;
  return {
    turns,
    recent: turns.slice(0, shown),
    earlier: turns.slice(shown),
    hiddenCount,
    expanded: open,
    toggle: hiddenCount ? { label: threadToggleLabel(hiddenCount, open), expanded: open } : null,
  };
}

/** The fold toggle's words: "Show 3 earlier" while folded, "Hide earlier" once open. */
export function threadToggleLabel(hiddenCount, expanded) {
  return expanded ? "Hide earlier" : `Show ${hiddenCount} earlier`;
}

export const BADGE_CODE_RE = /^[A-Z]{1,4}[0-9]{1,6}$/;
export const BADGE_KEY_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/i;
export const BADGE_FORBIDDEN_KEYS = new Set(["__proto__", "constructor", "prototype"]);
export const BADGE_PULSE_STATES = new Set(["waiting", "moving", "spinning", "stalled", "quota", "down", "clear"]);
export const BADGE_SYS_LEVELS = new Set(["ok", "warn", "crit"]);
// The job a Steer surface shows (`view`) and which role shows it (`viewRole`): both allowlisted enums.
export const BADGE_VIEWS = new Set(["deck", "agents", "machine", "you"]);
export const BADGE_VIEW_ROLES = new Set(["drawer", "mission"]);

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
  const level = (k) => (BADGE_SYS_LEVELS.has(ownValue(src, k)) ? ownValue(src, k) : "ok");
  const view = ownValue(src, "view");
  const viewRole = ownValue(src, "viewRole");
  const viewOk = BADGE_VIEWS.has(view) && BADGE_VIEW_ROLES.has(viewRole);
  return {
    total: badgeCount(ownValue(src, "total")),
    urgent: badgeCount(ownValue(src, "urgent")),
    actions: badgeCount(ownValue(src, "actions")),
    working: badgeCount(ownValue(src, "working")),
    later: badgeCount(ownValue(src, "later")),
    sysLevel: level("sysLevel"),
    levelLive: level("levelLive"),
    levelPlaybooks: level("levelPlaybooks"),
    view: viewOk ? view : "",
    viewRole: viewOk ? viewRole : "",
    offline: ownValue(src, "offline") === true,
    byOwner,
    byAgent,
  };
}

/**
 * Non-secret badge payload for shared("steer.badge"): counts and validated codes only.
 * Never includes tokens, URLs, subjects, or card bodies (see sanitizeSteerBadge).
 */
export function buildSteerBadge({
  items = [],
  parkedActions = [],
  sysLevel = "ok",
  offline = false,
  pulse = null,
  working = 0,
  later = 0,
  levelLive = null,
  levelPlaybooks = "ok",
  view = "",
  viewRole = "",
} = {}) {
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
    working: Array.isArray(working) ? working.length : working,
    later: Array.isArray(later) ? later.length : later,
    sysLevel,
    levelLive: levelLive === null ? sysLevel : levelLive,
    levelPlaybooks,
    view,
    viewRole,
    offline: Boolean(offline),
    byOwner,
    byAgent,
  });
}

// ---- 1-click setup / fix prompts (empty states and alerts).
//
// Every prompt a Steer surface can hand to an agent comes from this fixed, slug-keyed registry.
// No text from a payload is ever interpolated, except one strictly slug-validated tile / routine id
// in the audit prompt. Clients send it as one argv element (`hc send <terminal> <prompt>`, never a
// shell) or copy it to the clipboard when no terminal is pinned.

export const SETUP_SLUG_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/;

export const SETUP_PROMPTS = Object.freeze({
  other_boxes: "Use the steer-setup skill to add another box to Steer Live: run steer doctor --phase remote, apply each fix line, and send me a steer action card for any step only I can do.",
  playbooks: "Use the steer-setup skill to set up Steer Playbooks: propose the first scheduled routine for this box as a steer ask card, and add it only after I approve.",
  teams: "Use the steer-setup skill to connect my agent teams to Steer: run steer doctor --phase preflight, make sure each workspace orchestrator runs as a named hc terminal, and report back with a steer notice card.",
  watchers: "Use the steer-setup skill to set up Steer alert watchers: run steer doctor --phase alerts, propose the monitors as a steer ask card, and schedule only the ones I approve.",
});

/** Labels for the setup row: what the empty slot unlocks. */
export const SETUP_LABELS = Object.freeze({
  other_boxes: "Add another box",
  playbooks: "Set up your first playbook",
  teams: "Connect your agent teams",
  watchers: "Set up alert watchers",
});

/** Audit scopes: what kind of thing the validated id names. */
export const AUDIT_SCOPES = Object.freeze({
  tile: "Live tile",
  routine: "playbook routine",
  needs: "Live alerts",
  outbox: "undelivered message",
});

/** True for a registered setup slug (own key only, so prototype names never resolve). */
export function isSetupSlug(raw) {
  const slug = typeof raw === "string" ? raw : "";
  return SETUP_SLUG_RE.test(slug) && Object.prototype.hasOwnProperty.call(SETUP_PROMPTS, slug);
}

/** The fixed setup prompt for a registered slug, else "". */
export function setupPrompt(slug) {
  return isSetupSlug(slug) ? SETUP_PROMPTS[slug] : "";
}

/** Strict id check for an audit target: lowercase slug, 1..64 chars, no prototype names. */
export function isAuditId(raw) {
  const id = typeof raw === "string" ? raw : "";
  return SETUP_SLUG_RE.test(id) && !BADGE_FORBIDDEN_KEYS.has(id);
}

/**
 * The fixed "Audit & propose fix" prompt: one allowlisted scope and one slug-validated id, nothing
 * else from the payload. Returns "" for anything that does not validate.
 */
export function auditFixPrompt(scope, id) {
  const sc = typeof scope === "string" && Object.prototype.hasOwnProperty.call(AUDIT_SCOPES, scope) ? scope : "";
  if (!sc || !isAuditId(id)) return "";
  return `Audit Steer ${AUDIT_SCOPES[sc]} ${id}: use the steer-setup skill and steer doctor to find the cause, then propose the fix as a steer ask card. Change nothing until I approve.`;
}

// ---- Tap anything: one contextual composer --------------------------------------------------------
// A tap on a thing that needs judgment raises the Home composer with that thing pinned as { kind, id }.
// The server re-validates the ref and writes its own one-line "Re: <kind label> <id>"; a client display
// label is never sent. Kinds and their server labels (desk_d.CONTEXT_REF_KINDS mirrors this table):
export const CONTEXT_KINDS = Object.freeze({
  tile: "Live tile",
  needs: "Live alert",
  setup: "Setup",
  routine: "Playbook",
  outbox: "Undelivered message",
  team: "Team",
  card: "Card",
});

const CONTEXT_CARD_RE = /^[A-Z]{1,3}[1-9][0-9]{0,4}$/;
const CONTEXT_OUTBOX_RE = /^[1-9][0-9]{0,15}$/;

/** Strict { kind, id } check: own keys exactly kind + id, allowlisted kind, id valid for that kind. */
export function isContextRef(ref) {
  if (!ref || typeof ref !== "object" || Array.isArray(ref)) return false;
  const keys = Object.keys(ref);
  if (keys.length !== 2 || !keys.includes("kind") || !keys.includes("id")) return false;
  const { kind, id } = ref;
  if (typeof kind !== "string" || typeof id !== "string" || !Object.prototype.hasOwnProperty.call(CONTEXT_KINDS, kind)) return false;
  if (kind === "card") return CONTEXT_CARD_RE.test(id);
  if (kind === "setup") return isSetupSlug(id);
  if (kind === "outbox") return CONTEXT_OUTBOX_RE.test(id);
  return isAuditId(id);
}

/** A clean copy of a valid ref ({ kind, id } only), else null. */
export function cleanContextRef(ref) {
  return isContextRef(ref) ? { kind: ref.kind, id: ref.id } : null;
}

/** Short quiet label for a ref ("Live tile · swap", "Card C12"), the same text the server line carries. */
export function contextRefLabel(ref) {
  const r = cleanContextRef(ref);
  if (!r) return "";
  return r.kind === "card" ? `Card ${r.id}` : `${CONTEXT_KINDS[r.kind]} · ${r.id}`;
}

/** Per-kind draft key for sessionStorage ("ctx:tile:swap"), or "" for an invalid ref. */
export function contextDraftKey(ref) {
  const r = cleanContextRef(ref);
  return r ? `ctx:${r.kind}:${r.id}` : "";
}

// Fill chips (label ends in "…") only put text in the input; they never send.
const CONTEXT_TILE_FILLS = Object.freeze({
  swap: "What's using swap? ",
  memory: "What's using memory? ",
  cpu: "What's behind the load? ",
});
const CONTEXT_FILL_WHY = Object.freeze({ label: "Why now?…", fill: "Why is this happening now? " });

/**
 * Starter chips for a ref, at most 3: [{ label, send }] (a plain label sends its registry prompt, with the
 * 12s Undo) or [{ label, fill }] (a label ending in "…" fills the input). Send prompts come only from
 * auditFixPrompt / setupPrompt; card context has no starters at all. [] for anything invalid.
 */
export function contextStarters(kind, id, level = "ok") {
  const ref = cleanContextRef({ kind, id });
  if (!ref) return [];
  const loud = level === "warn" || level === "crit";
  const audit = (scope) => {
    const send = auditFixPrompt(scope, id);
    return send ? [{ label: "Audit & propose fix", send }] : [];
  };
  if (kind === "card") return [];
  if (kind === "tile") {
    const what = Object.prototype.hasOwnProperty.call(CONTEXT_TILE_FILLS, id)
      ? CONTEXT_TILE_FILLS[id]
      : (id.startsWith("disk-") ? "What's filling this disk? " : "");
    const fills = [...(what ? [{ label: `${what.trim()}…`, fill: what }] : []), CONTEXT_FILL_WHY];
    return [...(loud ? audit("tile") : []), ...fills].slice(0, 3);
  }
  if (kind === "needs") return [{ label: `Audit ${needsItemName(id)}`, send: auditFixPrompt("needs", id) }, CONTEXT_FILL_WHY];
  if (kind === "routine") return [...(loud ? audit("routine") : []), { label: "Change it…", fill: "Change this playbook so it " }];
  if (kind === "outbox") return [...audit("outbox"), { label: "Why does it keep failing?…", fill: "Why does this message keep failing? " }];
  if (kind === "setup") {
    const send = setupPrompt(id);
    return [...(send ? [{ label: "Set it up", send }] : []), { label: "What would this add?…", fill: "What would this add for me? " }];
  }
  if (kind === "team") return [{ label: "What's it stuck on?…", fill: "What is this team stuck on? " }];
  return [];
}

/** True for the stuck-delivery alert line, old wording ("2 held/failed deliveries") or new ("couldn't be delivered"). */
export function isStuckDeliveryAlert(text) {
  const s = String(text ?? "");
  return /^\d+ (?:held\/failed deliveries|messages? couldn't be delivered)$/.test(s);
}

// Live › Needs you line → the context id a tap carries ({ kind: "needs", id }); first match wins.
const NEEDS_ALERT_IDS = Object.freeze([
  [/^Disk \/ at/, "disk-root"], [/^Disk /, "disk"], [/swap/i, "swap"], [/memory|RAM low/i, "memory"],
  [/^Blocked:/, "blocked-agents"], [/orchestrator (?:down|offline|unverified)/i, "orchestrator-down"],
  [/bare shell/i, "bare-shell"], [/incident (?:watch|breaker)/i, "incident-watch"], [/spend cap/i, "spend-cap"],
  [/push receipt/i, "push-receipts"], [/attachment/i, "attachments"],
]);

/** The slug a Needs you line raises the composer with (a deterministic alert slug for unclassified lines). */
export function needsAlertId(text) {
  const s = String(text ?? "").trim();
  const orch = s.match(/^([a-z0-9][a-z0-9 _-]{0,31}?)\s+orchestrator\s+(?:down|offline|unverified)\b/i);
  if (orch) {
    const ws = orch[1].trim().toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
    const cand = ws ? `orchestrator-down-${ws}` : "orchestrator-down";
    return isAuditId(cand) ? cand : "orchestrator-down";
  }
  const disk = s.match(/^Disk\s+(\/[a-z0-9._/-]{1,40})\s+at\b/i);
  if (disk) {
    const mnt = disk[1];
    if (mnt === "/") return "disk-root";
    const slug = mnt.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
    const cand = slug ? `disk-${slug}` : "disk";
    return isAuditId(cand) ? cand : "disk";
  }
  const hit = NEEDS_ALERT_IDS.find(([re]) => re.test(s));
  if (hit) return hit[1];
  let hash = 2166136261;
  for (const ch of s) hash = Math.imul(hash ^ ch.codePointAt(0), 16777619) >>> 0;
  return `alert-${hash.toString(36)}`;
}

/** Deduplicate Needs you slugs within a rendered alert list so two pills never share one data-ctx-id. */
export function distinctNeedsAlertIds(list) {
  const bases = (Array.isArray(list) ? list : []).map((a) => (isAuditId(a && a.id) ? a.id : needsAlertId(a && a.text)));
  const reserved = new Set(bases);
  const used = new Set();
  return bases.map((base) => {
    if (!used.has(base)) {
      used.add(base);
      return base;
    }
    for (let n = 2; ; n += 1) {
      const suffix = `-${n}`;
      const stem = base.slice(0, Math.max(1, 64 - suffix.length)).replace(/-+$/, "") || "alert";
      const cand = `${stem}${suffix}`;
      if (isAuditId(cand) && !used.has(cand) && !reserved.has(cand)) {
        used.add(cand);
        return cand;
      }
    }
  });
}

/** Display-only names; prompt text always uses validated ids. */
export function needsItemName(id, title = "") {
  const names = { memory: "memory", swap: "swap", cpu: "load", "disk-root": "root disk",
    "blocked-agents": "blocked agents", "bare-shell": "bare shell", "spend-cap": "spend cap",
    "incident-watch": "incident watch", "push-receipts": "push receipts", attachments: "attachments" };
  if (Object.prototype.hasOwnProperty.call(names, id)) return names[id];
  if (id.startsWith("orchestrator-down-")) {
    const ws = id.slice(18).replace(/-/g, " ");
    return `${ws.charAt(0).toUpperCase()}${ws.slice(1)} orchestrator`;
  }
  if (id.startsWith("disk-")) return `${id.slice(5).replace(/-/g, " ")} disk`;
  return cleanSingleLine(title || id.replace(/-/g, " ")).slice(0, 28);
}

/** Section audit: at most eight distinct, validated non-incident targets. */
export function auditAllNeedsPrompt(ids) {
  const valid = [...new Set((Array.isArray(ids) ? ids : []).filter(id =>
    isAuditId(id) && !id.startsWith("sentry-incident-") && id !== "needs-you" && id !== "all"))].slice(0, 8);
  return valid.length < 2 ? "" : `Audit these open Steer Live alerts together: ${valid.join(", ")}. Find shared causes first, then propose fixes as one steer ask card. Change nothing until I approve.`;
}

/** One ordered list for phone and desktop. Titles and names never become prompt instructions. */
export function needsYouModel(data) {
  const norm = (x) => String(x || "").trim().toLowerCase();
  const bindUnique = (map, key, val) => {
    if (!key || !val) return;
    if (!map.has(key)) map.set(key, val);
    else if (map.get(key) !== val) map.set(key, null);
  };
  const bizList = Array.isArray(data?.incident_watch?.businesses) ? data.incident_watch.businesses : [];
  const labelToBiz = new Map();
  const idFallback = new Map();
  for (const b of bizList) {
    const id = norm(b?.business);
    if (!id) continue;
    const lbl = norm(b?.label || b?.business);
    bindUnique(labelToBiz, lbl, id);
    if (lbl !== id) bindUnique(idFallback, id, id);
  }
  const incidents = collectActiveAlerts(data?.incident_watch);
  const incidentSeen = new Set();
  const uniqueIncidents = [];
  const urgentByBiz = new Map();
  const watchByBiz = new Map();
  const incLabelToBiz = new Map();
  const incIdToBiz = new Map();
  incidents.forEach((incident, i) => {
    const rawBiz = norm(incident.business);
    const rawLbl = norm(incident.business_label);
    const bizId = rawBiz || (rawLbl ? (labelToBiz.get(rawLbl) || "") : "");
    const identity = `${bizId || rawLbl}:${String(incident.issue_id || incident.short_id || incident.permalink || i)}`;
    if (incidentSeen.has(identity)) return;
    incidentSeen.add(identity);
    uniqueIncidents.push({ incident, identity });
    if (bizId) {
      bindUnique(incIdToBiz, bizId, bizId);
      if (rawLbl) bindUnique(incLabelToBiz, rawLbl, bizId);
      const by = incident.severity_label === "urgent" ? urgentByBiz : watchByBiz;
      by.set(bizId, (by.get(bizId) || 0) + 1);
    }
  });
  const scopes = scopeAlerts(data);
  const machine = new Set(scopes.machine.map(a => a.text));
  const levels = Array.isArray(data?.alert_levels) ? data.alert_levels : [];
  const deliveries = (Array.isArray(data?.held_deliveries) ? data.held_deliveries : []).filter(r => r && CONTEXT_OUTBOX_RE.test(String(r.id)));
  const rows = [];
  const seen = new Set();
  (Array.isArray(data?.alerts) ? data.alerts : []).forEach((raw, i) => {
    const title = cleanSingleLine(String(raw ?? "")).slice(0, 200);
    if (!title || seen.has(title)) return;
    seen.add(title);
    // "<Business>: N urgent|watch alerts" collapses into the incident rows below that it covers; any rest stays.
    const summary = title.match(/^(.+?):\s*(\d+)\s+(urgent|watch) alerts?$/i);
    if (summary) {
      const sev = summary[3].toLowerCase();
      const teamKey = norm(summary[1]);
      const total = Number(summary[2]);
      const summaryBiz = bizList.length
        ? (labelToBiz.has(teamKey) ? labelToBiz.get(teamKey) : (idFallback.get(teamKey) || null))
        : (incLabelToBiz.has(teamKey) ? incLabelToBiz.get(teamKey) : (incIdToBiz.get(teamKey) || null));
      const covered = summaryBiz ? ((sev === "urgent" ? urgentByBiz : watchByBiz).get(summaryBiz) || 0) : 0;
      if (total > 0 && covered >= total) return;
      if (total > 0 && covered > 0) {
        const rem = total - covered;
        const remTitle = `${summary[1].trim()}: ${rem} more ${sev} alert${rem === 1 ? "" : "s"}`;
        rows.push({ title: remTitle, text: remTitle, kind: "agent", level: levels[i] === "crit" ? "crit" : "warn", auditable: true });
        return;
      }
    }
    const delivery = isStuckDeliveryAlert(title);
    if (delivery && Array.isArray(data?.held_deliveries)) return;
    const kind = delivery ? "delivery" : /spend cap/i.test(title) ? "spend" : machine.has(title) ? "machine" : "agent";
    rows.push({ title, text: title, kind, level: levels[i] === "crit" ? "crit" : "warn", auditable: !delivery });
  });
  if (deliveries.length) rows.push({ id: "stuck-deliveries", title: `${deliveries.length} messages couldn't be delivered`, kind: "delivery", level: [...scopes.fleet, ...scopes.machine].some(a => isStuckDeliveryAlert(a.text) && a.level === "crit") ? "crit" : "warn", auditable: false, deliveries });
  uniqueIncidents.forEach(({ incident, identity }) => {
    const id = `sentry-incident-${needsAlertId(identity)}`;
    rows.push({ id, title: [incident.business_label || incident.business, incident.short_id, incident.title].filter(Boolean).join(" · ") || "Sentry incident",
      kind: "incident", level: incident.severity_label === "urgent" ? "crit" : "warn", auditable: false, incident });
  });
  const ids = distinctNeedsAlertIds(rows);
  rows.forEach((r, i) => {
    r.id = ids[i]; r.key = `needs:${r.id}`;
    r.displayName = needsItemName(r.text ? needsAlertId(r.text) : r.id, r.title);
    r.why = r.incident ? (r.incident.severity_label === "urgent" ? "Urgent" : "Watch") : "";
  });
  const order = { incident: 0, agent: 1, delivery: 2, machine: 3, spend: 4 };
  rows.sort((a, b) => (a.level === "crit" ? 0 : 1) - (b.level === "crit" ? 0 : 1) || order[a.kind] - order[b.kind]);
  return { rows, count: rows.length, allIds: rows.filter(r => r.auditable).map(r => r.id).slice(0, 8) };
}

// Bare keys only move, open, look and undo. A stray key must never answer, close, park, snooze or hand off a card:
// those take a click, or a modifier chord the operator binds to `steer.<name>` in keys.json.
const TRIAGE_KEYS = lookupTable({
  j: "next", k: "prev", arrowdown: "next", arrowup: "prev",
  r: "reply", u: "undo", t: "peek", tab: "shelf", escape: "back", enter: "open",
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
  // Shift+Enter jumps into Coding Mode on the selected card's live agent pane.
  if (key === "enter" && modifiers && modifiers.shift) return { cmd: "coding" };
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

// ---- Slice 2: Quiet Balance Deck footer strip, card links, Activity paging, System dashboard model.

function quietCount(raw) {
  const n = Number(raw);
  return Number.isFinite(n) && n > 0 ? Math.min(Math.floor(n), 100000) : 0;
}

function quietPlural(n, one, many) {
  return `${n} ${n === 1 ? one : many}`;
}

function quietAlertSeverity(a) {
  const meta = ownValue(a, "alert_meta");
  const raw = ownValue(a, "severity_label") ?? ownValue(a, "severity") ?? ownValue(meta, "severity") ?? ownValue(a, "urgency");
  const s = String(raw ?? "").trim().toLowerCase();
  return s === "urgent" || s === "p0" || s === "crit" ? "urgent" : "watch";
}

const QUIET_TONE_BY_STATUS = lookupTable({ waiting_on_you: "decision", down: "urgent", stalled: "watch", working: "active" });

/**
 * Per-team tone for the quiet strip's micro-dots and expanded Live Teams rows, from the team's status
 * (teamStatus): a Pulse row, or an older server's bare state word.
 */
export function quietTeamTone(row) {
  const status = teamStatus(row && typeof row === "object" ? row : { state: row });
  return ownValue(QUIET_TONE_BY_STATUS, status.key) || "calm";
}

/**
 * Quiet Balance Deck footer strip (HS199 = A / D182): a calm, label-free one-line summary.
 * Pure and null-prototype safe: inputs are read through own properties only.
 * Returns { tone, text, segments: [{ key, label, tone }], teams: [{ owner, tone }] }.
 * Tones: "urgent" | "watch" | "active" | "calm".
 * Status primitives: the strip owns the fleet (alerts, down / stalled teams, "N teams active") and
 * today ("N parked", "N done today"). In-flight requests ("N working") belong to Activity, so the strip
 * never counts them and never says "working" or "waiting". With nothing loud, the line reads today only
 * ("1 parked · 47 done today", else "All calm"); "N teams active" stays a segment behind the chevron.
 */
export function summarizeQuietPulseStrip({ pulse = [], alerts = [], parkedCount = 0, completedToday = 0 } = {}) {
  const rows = (Array.isArray(pulse) ? pulse : []).filter((r) => r && typeof r === "object");
  const alertList = (Array.isArray(alerts) ? alerts : []).filter((a) => a && typeof a === "object");
  const urgentAlerts = alertList.filter((a) => quietAlertSeverity(a) === "urgent").length;
  const alertsN = alertList.length;
  const teams = [];
  let active = 0;
  let down = 0;
  let stalled = 0;
  let waitingOnYou = 0;
  for (const row of rows) {
    const owner = String(ownValue(row, "owner") ?? ownValue(row, "id") ?? "").trim().toLowerCase();
    if (!owner || BADGE_FORBIDDEN_KEYS.has(owner)) continue;
    const tone = quietTeamTone(row);
    teams.push({ owner, tone });
    if (tone === "urgent") down += 1;
    else if (tone === "watch") stalled += 1;
    else if (tone === "decision") waitingOnYou += 1;
    if (tone === "active" || (tone !== "urgent" && quietCount(ownValue(row, "active_count")) > 0)) active += 1;
  }
  const parked = quietCount(parkedCount);
  const done = quietCount(completedToday);

  const segments = [];
  if (alertsN) segments.push({ key: "alerts", label: quietPlural(alertsN, "alert", "alerts"), tone: urgentAlerts ? "urgent" : "watch" });
  if (down) segments.push({ key: "down", label: `${down} down`, tone: "urgent" });
  if (stalled) segments.push({ key: "stalled", label: `${stalled} stalled`, tone: "watch" });
  if (active) segments.push({ key: "active", label: `${quietPlural(active, "team", "teams")} active`, tone: "active" });
  if (parked) segments.push({ key: "parked", label: `${parked} parked`, tone: "action" });
  if (done) segments.push({ key: "done", label: `${done} done today`, tone: "calm" });

  const tone = (urgentAlerts || down) ? "urgent"
    : (alertsN || stalled) ? "watch"
      : (active || waitingOnYou) ? "active"
        : "calm";
  const loud = segments.filter((s) => s.key === "alerts" || s.key === "down" || s.key === "stalled");
  const quiet = segments.filter((s) => !loud.includes(s));
  // Caught up (nothing loud): one quiet line about today ("1 parked · 17 done today"). "N teams active" folds
  // behind the chevron (the dots and Live Teams show it), so it never sits beside the "N working" pill
  // counting a different thing.
  const today = quiet.filter((s) => s.key !== "active").map((s) => s.label);
  let parts;
  if (!loud.length) parts = today.length ? today : ["All calm"];
  else if (!active) parts = [...loud.map((s) => s.label), quiet.length ? quiet.map((s) => s.label).join(" · ") : "All else calm"];
  else parts = segments.map((s) => s.label);
  return { tone, text: parts.filter(Boolean).join(" · "), segments, teams };
}

/**
 * Quiet strip "Active Alerts" rows from alert cards in /api/state plus Incident Watch alerts
 * from /api/system, deduped by card code. Rows: { code ("" when no card), label, urgent }.
 */
export function quietAlertRows(cardAlerts = [], incidentAlerts = []) {
  const out = [];
  const seen = new Set();
  const push = (code, owner, label, urgent) => {
    const c = storedCardCode(code);
    const key = `${owner}\n${c}`; // one row per card: the same code in two workspaces is two cards
    if (c && seen.has(key)) return;
    if (c) seen.add(key);
    out.push({ code: c, owner, label: String(label || c || "Alert").slice(0, 140), urgent: Boolean(urgent) });
  };
  for (const a of Array.isArray(cardAlerts) ? cardAlerts : []) {
    if (!a || typeof a !== "object") continue;
    push(ownValue(a, "code"), alertWorkspace(a), ownValue(a, "subject"), quietAlertSeverity(a) === "urgent");
  }
  for (const a of Array.isArray(incidentAlerts) ? incidentAlerts : []) {
    if (!a || typeof a !== "object") continue;
    const code = ownValue(a, "steer_card_code");
    const label = [ownValue(a, "business_label") ?? ownValue(a, "business"), ownValue(a, "short_id") ?? ownValue(a, "title")]
      .filter((x) => x !== undefined && x !== null && String(x).trim()).map(String).join(" · ");
    push(code, alertWorkspace(a), label, quietAlertSeverity(a) === "urgent");
  }
  return out.slice(0, 50);
}

// The card grammar as a row may store it: ASCII letters in either case, no padding, nothing else.
const STORED_CARD_CODE_RE = /^[A-Za-z]{1,3}[1-9][0-9]{0,4}$/;

/**
 * The one reading of a stored card code that a link or an action may be built from: the RAW value is checked
 * against the ASCII card grammar first and only then uppercased; anything else is "" (no pill, no tap).
 *
 * The server finds a card by comparing codes through SQLite's UPPER(), which maps ASCII letters only and trims
 * nothing. So "a1" is the card "A1" (a legacy twin of another workspace's "A1"), but a padded " a1" or a
 * non-ASCII look-alike is a different row: trimming or Unicode-uppercasing it would show one card's subject
 * on a link that opens another. Every row-to-action path reads a code through this, on web and in Herdr
 * (system_status._stored_card_code is the same rule on the server). The workspace beside it is never changed.
 */
export function storedCardCode(stored) {
  return typeof stored === "string" && STORED_CARD_CODE_RE.test(stored) ? stored.toUpperCase() : "";
}

/**
 * The workspace an alert's card belongs to, exactly as given, or "" when the alert cannot name one: an alert
 * card's own `owner`, else an Incident Watch issue's `business` (its card is filed in that workspace, and the
 * Pulse reads the issue by that same key). Every "open card" from an alert needs this next to the code: a
 * code alone can be another workspace's card, so with "" a client opens the alert or team view and asks for
 * no card.
 */
export function alertWorkspace(alert) {
  if (!alert || typeof alert !== "object") return "";
  for (const key of ["owner", "business"]) {
    const given = ownValue(alert, key);
    if (typeof given === "string" && given) return given;
  }
  return "";
}

/** Sum of today's cleared cards from /api/state recent_stats (own-property read). */
export function completedTodayFromStats(stats) {
  return quietCount(ownValue(stats, "cleared_today"));
}

const CARD_LINK_MAX = 2048;
const CARD_LINK_PARAM_RE = /[?&]card=([^&#]*)/g;

/**
 * Parse a Steer card URL clicked in a terminal (`...?card=PS12`). Returns the strictly
 * validated card code (^[A-Z]{1,4}[0-9]{1,6}$) or null for anything else: non-http(s)
 * schemes, control characters, credentials, oversized input, or conflicting card params.
 */
export function parseSteerCardLink(raw) {
  const s = typeof raw === "string" ? raw : "";
  if (!s || s.length > CARD_LINK_MAX) return null;
  if (/[\u0000- \u007f-\u009f]/.test(s)) return null;
  const m = /^https?:\/\/([^/?#]+)[^?#]*(\?[^#]*)?(#.*)?$/i.exec(s);
  if (!m || m[1].includes("@") || !m[2]) return null;
  const codes = [];
  for (const hit of m[2].matchAll(CARD_LINK_PARAM_RE)) codes.push(hit[1]);
  if (!codes.length) return null;
  const code = codes[0];
  if (codes.some((c) => c !== code)) return null;
  return BADGE_CODE_RE.test(code) ? code : null;
}

/* ---- History: Workspace ledger (group=thread) shared by the PWA and Herdr Desktop ----
 * The server owns every number (a card's `counts`, its remaining rows in `more`) and every page position
 * (`more[workspace].before`, a cursor). The client keys rows by (workspace, thread) and adds nothing up from them. */

/** Date pills over History; a search query always looks across all time. */
export const HISTORY_WINDOWS = Object.freeze([
  Object.freeze({ id: "today", label: "Today" }),
  Object.freeze({ id: "week", label: "This week" }),
  Object.freeze({ id: "all", label: "All time" }),
]);
/** Normalize remembered client selections; the server still accepts the retired `earlier` filter. */
function historyWindow(value) {
  if (value === "earlier") return "all";
  return HISTORY_WINDOWS.some((w) => w.id === value) ? value : "today";
}

export const HISTORY_PAGE_SIZE = 30;
export const HISTORY_Q_MAX = 120;

/** Bounded search text: control chars out, whitespace collapsed, <= 120 chars. */
export function cleanHistoryQuery(raw) {
  return String(raw || "").replace(/[\u0000-\u001f\u007f]+/g, " ").replace(/\s+/g, " ").trim().slice(0, HISTORY_Q_MAX).trim();
}

/**
 * A workspace id exactly as the server archived it: never case-folded, aliased or special-cased (a workspace may be
 * called "all", "constructor" or "prototype", and a retired id still owns its threads). "" when it is not id-shaped
 * (BADGE_KEY_RE starts with a letter or digit, so "__proto__" never is).
 */
function historyOwner(raw) {
  return typeof raw === "string" && BADGE_KEY_RE.test(raw) ? raw : "";
}

/**
 * A map keyed by workspace id. Ids are data, so the map has no prototype: no id can collide with an inherited name,
 * and every read is an own-key read (ownValue / Object.keys).
 */
function ownerMap(...sources) {
  return Object.assign(Object.create(null), ...sources);
}

/**
 * Normalized /api/recent?group=thread query: window allowlisted, q bounded (q set -> window "all"), owner exact,
 * `before` the server's own cursor (opaque here, bounded).
 */
export function historyQuery({ offset = 0, owner = "", window = "today", q = "", before = "" } = {}) {
  const query = cleanHistoryQuery(q);
  const win = historyWindow(window);
  const off = Number(offset);
  return {
    group: "thread",
    offset: Number.isInteger(off) && off > 0 ? Math.min(off, 100000) : 0,
    limit: HISTORY_PAGE_SIZE,
    owner: historyOwner(owner),
    window: query ? "all" : win,
    q: query,
    before: typeof before === "string" && before.length <= 96 ? before : "",
  };
}

/** The same query as a URL search string (stable key order, every value encoded). */
export function historyQueryString(params) {
  const p = historyQuery(params || {});
  const parts = ["group=thread", `offset=${p.offset}`, `limit=${p.limit}`, `window=${p.window}`];
  if (p.owner) parts.push(`owner=${encodeURIComponent(p.owner)}`);
  if (p.q) parts.push(`q=${encodeURIComponent(p.q)}`);
  if (p.before) parts.push(`before=${encodeURIComponent(p.before)}`);
  return parts.join("&");
}

function historyText(raw, max = 120) {
  const s = stripWirePrefix(cleanSingleLine(raw));
  if (/^(?:acknowledged|ack|got it)$/i.test(s)) return "";
  return truncateText(s, max);
}

/**
 * One outcome line for a thread: { tone, letter, label, text, line }. tone is chose | working | done | waiting | note |
 * read | folded | replied. Never shows a raw `steer:` prefix or a bare "Acknowledged".
 */
export function formatHistoryOutcome(outcome) {
  const o = outcome && typeof outcome === "object" ? outcome : {};
  const type = String(ownValue(o, "type") || "");
  const text = historyText(ownValue(o, "text"));
  const letterRaw = String(ownValue(o, "letter") || "").toUpperCase();
  const letter = /^[A-Z]$/.test(letterRaw) ? letterRaw : "";
  let tone = type;
  let label = "";
  let body = text;
  if (type === "chose") label = letter ? `Chose ${letter}` : "Chose";
  else if (type === "working") label = "Working";
  else if (type === "done") label = "Done";
  else if (type === "waiting") { label = "No update"; body = text ? `You said “${truncateText(text, 90)}”` : ""; }
  else if (type === "replied") { label = "You said"; body = text ? `“${truncateText(text, 100)}”` : ""; }
  else if (type === "note") label = "Note";
  else if (type === "folded") label = "Folded into";
  else { tone = "read"; label = "Read"; }
  if (type === "folded" && !body) body = "a newer card";
  const line = body ? `${label} · ${body}` : label;
  return { tone, letter: type === "chose" ? letter : "", label, text: body, line };
}

/** Compact mono time for a History row: 6m · 2h · Tue 18:40 (this week) · 27 Nov (older). Local time. */
export function historyTimeLabel(iso, nowMs = Date.now()) {
  const ts = Date.parse(String(iso || ""));
  if (!Number.isFinite(ts)) return "";
  const mins = Math.max(0, Math.floor((nowMs - ts) / 60000));
  if (mins < 1) return "now";
  if (mins < 60) return `${mins}m`;
  if (mins < 12 * 60) return `${Math.floor(mins / 60)}h`;
  const dt = new Date(ts);
  const hh = String(dt.getHours()).padStart(2, "0");
  const mm = String(dt.getMinutes()).padStart(2, "0");
  if (mins < 6 * 24 * 60) return `${["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][dt.getDay()]} ${hh}:${mm}`;
  const mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][dt.getMonth()];
  return `${dt.getDate()} ${mon}`;
}

/** Row title: the thread's newest readable title, else the root's. */
export function historyRowTitle(r) {
  const pick = [ownValue(r, "title"), ownValue(r, "subject"), ownValue(r, "root_subject")]
    .map((v) => cleanSingleLine(v)).find((v) => v && v !== "Thought dump");
  return pick || "Thought dump";
}

/** A dump can have both a rewritten subject and a newer card as its title. */
export function historyNoteLine(r) {
  if (ownValue(r, "root_kind") !== "dump") return "";
  const note = historyText(ownValue(r, "root_note"), 140);
  const title = historyRowTitle(r);
  const outcome = formatHistoryOutcome(ownValue(r, "outcome"));
  if (!note || note === title || (title.endsWith("…") && note.startsWith(title.slice(0, -1)))
      || (outcome.tone === "note" && note === outcome.text)) return "";
  return `You · ${note}`;
}

function historyCount(raw) {
  return Number.isSafeInteger(raw) && raw > 0 ? raw : 0;
}

/** The server's { workspace: threads }: safe keys and positive counts only; `only` keeps one workspace. */
function historyCounts(raw, only = "") {
  const out = ownerMap();
  for (const key of raw && typeof raw === "object" ? Object.keys(raw) : []) {
    const n = historyCount(raw[key]);
    if (n > 0 && historyOwner(key) === key && (!only || key === only)) out[key] = n;
  }
  return out;
}

/** The server's { workspace: { left, before } }: what a card has not shown yet and the cursor that loads it. */
function historyMore(raw, only = "") {
  const out = ownerMap();
  for (const key of raw && typeof raw === "object" ? Object.keys(raw) : []) {
    const left = historyCount(ownValue(raw[key], "left"));
    const before = ownValue(raw[key], "before");
    if (left > 0 && typeof before === "string" && before && historyOwner(key) === key && (!only || key === only)) {
      out[key] = { left, before };
    }
  }
  return out;
}

/** A row's identity is (workspace, thread root): the same code can exist in two workspaces. "" = not a ledger row. */
export function historyRowKey(r) {
  const owner = historyOwner(ownValue(r, "owner"));
  const root = String(ownValue(r, "root_code") || ownValue(r, "code") || "").toUpperCase();
  return owner && BADGE_CODE_RE.test(root) ? `${owner} ${root}` : "";
}

/**
 * Workspace ledger groups for History, mirroring Working: [{ owner, isSystem, items, total, more, divider }]. System
 * pinned first (divider after it when businesses follow), then businesses by most recent activity. `total` is the
 * server's thread count for the workspace over the whole selected range, and `more` its { left, before } when rows
 * are still to load. A workspace with no rows loaded yet still gets its card, busiest first. Without server counts
 * (the offline snapshot, an older server) a card waits for the complete list before counting its rows.
 */
export function groupHistoryByWorkspace(items, { workspaces = [], counts = null, more = null, complete = true } = {}) {
  const sorted = (Array.isArray(items) ? items.filter((r) => r && typeof r === "object") : [])
    .slice()
    .sort((a, b) => (Date.parse(b.last_at || b.resolved_at || "") || 0) - (Date.parse(a.last_at || a.resolved_at || "") || 0));
  const byOwner = new Map();
  for (const r of sorted) {
    const owner = historyOwner(r.owner) || "unknown";
    if (!byOwner.has(owner)) byOwner.set(owner, { owner, items: [] });
    byOwner.get(owner).items.push(r);
  }
  const known = counts && typeof counts === "object" ? historyCounts(counts) : null;
  const unloaded = Object.keys(known || {})
    .filter((o) => !byOwner.has(o))
    .sort((a, b) => known[b] - known[a] || a.localeCompare(b))
    .map((owner) => ({ owner, items: [] }));
  const groups = pinSystemFirst([...byOwner.values(), ...unloaded], workspaces);
  return groups.map((g, i) => ({
    owner: g.owner,
    isSystem: Boolean(g.isSystem),
    items: g.items,
    total: known ? historyCount(ownValue(known, g.owner)) : complete && !ownValue(more, HISTORY_REST) ? g.items.length : null,
    more: ownValue(historyMore(more, g.owner), g.owner) || null,
    divider: Boolean(g.isSystem) && i === 0 && groups.length > 1,
  }));
}

/** The continuation key for an older server: it sends `has_more` but no per-workspace `more`. */
export const HISTORY_REST = "*";
/** Maximum requests in one automatic drain, including page 1. Retry starts a new bounded drain. */
export const HISTORY_DRAIN_MAX_PAGES = 40;
/** An unpaged ledger on screen is refreshed once it is this old. */
export const HISTORY_REFRESH_MS = 20000;

/** endHistoryLoad's answer when the server refused a card's cursor as stale: the ledger was emptied, ask for page 1. */
export const HISTORY_RELOAD = "reload";

function withoutKey(obj, key) {
  const out = ownerMap(obj && typeof obj === "object" ? obj : null);
  delete out[key];
  return out;
}

/**
 * Merge one ledger answer into History state { items, counts, more }. Rows are keyed by (workspace, thread); every
 * number is the server's own, never one worked out from the rows on screen.
 *  - owner "": page 1 replaces everything.
 *  - a workspace: that card's next rows. Only its rows, its count and its `more` are accepted; other cards stay.
 *  - HISTORY_REST: the next rows of an older server's list, appended.
 * An older server sends neither `counts` nor `more`: counts stay null and its `has_more` drains the list automatically.
 */
export function mergeHistoryPage(prev, page, { owner = "" } = {}) {
  const only = owner === HISTORY_REST ? "" : historyOwner(owner);
  const append = Boolean(only) || owner === HISTORY_REST;
  const items = append && Array.isArray(ownValue(prev, "items")) ? ownValue(prev, "items").slice() : [];
  const seen = new Set(items.map(historyRowKey));
  for (const r of Array.isArray(ownValue(page, "items")) ? ownValue(page, "items") : []) {
    const key = historyRowKey(r);
    if (!key || seen.has(key) || (only && r.owner !== only)) continue;
    seen.add(key);
    items.push(r);
  }
  const counts = ownValue(page, "counts");
  const more = ownValue(page, "more");
  const numbered = Boolean(counts && typeof counts === "object" && more && typeof more === "object");
  if (only) {
    const total = ownValue(counts, only);
    const remaining = ownValue(more, only);
    const shown = items.filter((r) => r.owner === only).length;
    // A cursor belongs to one verified ledger generation. Missing metadata cannot finish it,
    // and a changed total requires a fresh page 1 rather than patching two generations together.
    const validMore = numbered && !Array.isArray(more) && (remaining === undefined
      || (Number.isSafeInteger(remaining?.left) && remaining.left > 0
        && typeof remaining.before === "string" && remaining.before.length > 0));
    if (!Number.isSafeInteger(total) || total !== ownValue(ownValue(prev, "counts"), only)
      || !validMore || shown + (remaining?.left || 0) !== total) {
      return { items: ownValue(prev, "items"), counts: ownValue(prev, "counts"), more: ownValue(prev, "more") };
    }
    return {
      items,
      counts: ownerMap(withoutKey(ownValue(prev, "counts"), only), historyCounts(counts, only)),
      more: ownerMap(withoutKey(ownValue(prev, "more"), only), historyMore(more, only)),
    };
  }
  if (numbered) return { items, counts: historyCounts(counts), more: historyMore(more) };
  return { items, counts: null, more: ownerMap(ownValue(page, "has_more") === true ? { [HISTORY_REST]: {} } : null) };
}

/** The shared History state both clients hold (Herdr Desktop spreads it into its Activity state). */
export function newHistoryState() {
  return {
    window: "today",
    q: "",
    items: [],
    counts: null, // { workspace: threads } for the selected range; null until a server that counts has answered
    more: ownerMap(), // { workspace: { left, before } } from the server; HISTORY_REST: {} for an older server's list
    loaded: false,
    failed: false, // the last page 1 did not arrive
    paged: false, // keep expanded rows between same-day polls; reopen and day changes still refresh
    fetchedAt: 0,
    rangeEndsAt: 0, // server midnight belonging to the loaded ledger, in milliseconds
    observedRangeEndsAt: 0, // latest state observation, including absence after a server rollback
    refreshRequested: false, // page 1 is owed when visible and idle
    drain: null, // one open's restart budget; retained while its requests are running or paused
    gen: 0, // one generation per page 1: an answer from an older generation is stale
    drainPages: 0,
    positions: ownerMap(), // requested cursors/offsets per workspace in this drain
    errors: [], // failed or non-advancing continuations; an explicit retry clears the owner
    pending: [], // requests in flight: "" (page 1), a workspace, or HISTORY_REST
  };
}

/**
 * Pick a range or a search. The ledger restarts empty, so no row, number or button of the old filter stays on
 * screen, and every answer still in flight for it is dropped.
 */
export function resetHistory(h, { window = h.window, q = h.q } = {}) {
  return Object.assign(h, {
    window: historyWindow(window),
    q: cleanHistoryQuery(q),
    items: [],
    counts: null,
    more: ownerMap(),
    loaded: false,
    failed: false,
    paged: false,
    drainPages: 0,
    positions: ownerMap(),
    errors: [],
    pending: [],
    refreshRequested: true,
    drain: null,
    gen: (Number(h.gen) || 0) + 1,
  });
}

/**
 * Start one ledger request and return its ticket { gen, owner, query }, or null when there is nothing to ask.
 * owner "" is page 1 of the selected filter. A workspace (or HISTORY_REST) is that card's next rows: allowed only
 * while the server said it has more and it is not already loading, so a button can never ask twice or ask for a
 * filter that is no longer on screen. Cards load side by side; a tap outranks a background refresh in flight.
 */
export function beginHistoryLoad(h, owner = "", { automatic = false } = {}) {
  const pending = Array.isArray(h.pending) ? h.pending : [];
  h.window = historyWindow(h.window);
  const filter = { window: h.window, q: h.q };
  if (!owner) {
    if (!h.drain) h.drain = { restarts: 0 };
    if (!automatic) h.drainPages = 0;
    h.drainPages++;
    h.positions = ownerMap();
    h.gen = (Number(h.gen) || 0) + 1;
    h.pending = [""];
    h.refreshRequested = false;
    return { gen: h.gen, owner: "", query: historyQuery(filter) };
  }
  const more = ownValue(h.more, owner);
  if (!more || pending.includes(owner)) return null;
  if (!automatic) {
    h.drainPages = 0;
    h.positions = withoutKey(h.positions, owner);
  }
  const page = owner === HISTORY_REST ? { offset: h.items.length } : { owner, before: more.before };
  const query = historyQuery({ ...filter, ...page });
  const position = owner === HISTORY_REST ? query.offset : query.before;
  const seen = ownValue(h.positions, owner) || [];
  if ((automatic && h.errors.includes(owner)) || h.drainPages >= HISTORY_DRAIN_MAX_PAGES || seen.includes(position)) {
    if (!h.errors.includes(owner)) h.errors.push(owner);
    return null;
  }
  if (!h.drain || !automatic) h.drain = { restarts: 0 };
  h.drainPages++;
  h.positions[owner] = [...seen, position];
  h.errors = (h.errors || []).filter((o) => o !== owner);
  const refreshing = pending.includes("");
  if (refreshing) h.gen = (Number(h.gen) || 0) + 1;
  h.pending = refreshing ? [owner] : [...pending, owner];
  return { gen: h.gen, owner, query };
}

/**
 * Land one answer (`page` null when the request failed). False means stale: another filter or a newer page 1 has
 * replaced the request, so the caller ignores it. HISTORY_RELOAD means the server refused this card's cursor
 * (`stale`: its ledger changed since the page on screen was cut, or the range rolled over at midnight). Nothing of
 * the old ledger is kept or patched: it is emptied here and the caller asks for page 1.
 */
export function endHistoryLoad(h, ticket, page, nowMs = Date.now()) {
  const pending = Array.isArray(h.pending) ? h.pending : [];
  if (!ticket || ticket.gen !== h.gen || !pending.includes(ticket.owner)) return false;
  if (ticket.owner && ownValue(page, "stale") === true) {
    const drain = h.drain;
    resetHistory(h);
    h.drain = drain;
    h.drain.restarts++;
    return HISTORY_RELOAD;
  }
  h.pending = pending.filter((o) => o !== ticket.owner);
  const ok = Boolean(page && typeof page === "object");
  const previousLength = h.items.length;
  const merged = ok ? mergeHistoryPage(h, page, { owner: ticket.owner }) : null;
  // A continuation must advance its own ledger even when it claims to be the last page.
  // Keep the verified count and cursor intact so the existing Retry can ask that position again.
  const noProgress = ticket.owner && ok && merged.items.length <= previousLength;
  if (ok && !noProgress) Object.assign(h, merged);
  if (ticket.owner) {
    const next = ownValue(h.more, ticket.owner);
    const nextPosition = ticket.owner === HISTORY_REST
      ? historyQuery({ offset: h.items.length }).offset : next?.before;
    const stalled = noProgress || (next && (ownValue(h.positions, ticket.owner) || []).includes(nextPosition));
    if (!ok || stalled) h.errors = [...(h.errors || []), ticket.owner];
  } else if (ok) h.errors = [];
  if (!ticket.owner) {
    Object.assign(h, { loaded: h.loaded || ok, failed: !ok, paged: ok ? false : h.paged, fetchedAt: nowMs });
    if (ok) {
      const boundary = Date.parse(ownValue(page, "history_range_ends_at"));
      h.rangeEndsAt = Number.isFinite(boundary) ? boundary
        : h.observedRangeEndsAt > nowMs ? h.observedRangeEndsAt : 0;
    }
  } else if (ok) h.paged = true;
  if (ok && !h.pending.length && !Object.keys(h.more).length) h.drain = null;
  return true;
}

/** Keep state observations separate from the loaded ledger's day, even when the device clock lags. */
export function updateHistoryBoundary(h, iso, nowMs = Date.now()) {
  const boundary = Date.parse(iso);
  h.observedRangeEndsAt = Number.isFinite(boundary) ? boundary : 0;
  if (!h.loaded) return;
  if (h.rangeEndsAt > 0) {
    if (nowMs >= h.rangeEndsAt || (h.observedRangeEndsAt > 0 && h.observedRangeEndsAt !== h.rangeEndsAt)) {
      h.refreshRequested = true;
    }
  } else if (h.observedRangeEndsAt > 0) {
    h.rangeEndsAt = h.observedRangeEndsAt; // state-only boundary support for older ledger endpoints
  }
}

/** Reopen requests survive pending pages; the server's day edge also refreshes a paged ledger. */
export function historyRefreshDue(h, nowMs = Date.now(), maxAgeMs = HISTORY_REFRESH_MS) {
  if (!h) return false;
  if (maxAgeMs === 0 || (h.loaded && h.rangeEndsAt > 0 && nowMs >= h.rangeEndsAt)) h.refreshRequested = true;
  if (Array.isArray(h.pending) && h.pending.length) return false;
  const fetched = Number(h.fetchedAt) || 0;
  // Older servers cannot supply a timezone boundary: limit cache age without guessing device midnight.
  return h.refreshRequested || (!h.paged && nowMs - fetched >= maxAgeMs)
    || (h.paged && !h.rangeEndsAt && nowMs - fetched >= 86400000);
}

/** Next expanded workspace to finish; a hidden view settles completed drains but keeps unfinished ones paused. */
export function nextHistoryLoad(h, collapsed = new Set(), { paused = false } = {}) {
  if (h.pending.length) return null;
  const ready = Object.keys(h.more).filter((owner) => !(h.errors || []).includes(owner)
    && (owner === HISTORY_REST || !collapsed.has(owner)));
  // Unused cursors in collapsed cards do not keep this drain alive, even when its last answer lands hidden.
  if (!ready.length) h.drain = null;
  if (paused) return null;
  if (h.drainPages >= HISTORY_DRAIN_MAX_PAGES) {
    h.errors.push(...ready);
    h.drain = null;
    return null;
  }
  return ready[0] ?? null;
}

/**
 * The History tab's number: the server's thread total for the range on screen, which is the sum of the workspace
 * numbers (`activity` = the History state), so Today, This week and Earlier each show their own. Before the ledger
 * has loaded, Today falls back to the server's `threads_today` (the same query); any other range shows nothing yet.
 */
export function historyTabCount(activity, recentStats) {
  const counts = ownValue(activity, "counts");
  // Each workspace number is a safe integer, but their sum need not be: cap it so the tab never shows a rounded total.
  if (counts && typeof counts === "object") {
    return Math.min(Object.values(historyCounts(counts)).reduce((n, c) => n + c, 0), Number.MAX_SAFE_INTEGER);
  }
  const win = ownValue(activity, "window") || "today";
  return win === "today" && !ownValue(activity, "q") ? historyCount(ownValue(recentStats, "threads_today")) : 0;
}

/** "1 thread" / "23 threads": the one unit every History number uses. */
export function historyThreadsLabel(n) {
  return n === null ? "Counting threads…" : quietPlural(historyCount(n), "thread", "threads");
}

/** Accessible name for one ledger row: title, outcome, turns, time (workspace is the card's own heading). */
export function historyRowAriaLabel(r, nowMs = Date.now()) {
  const o = formatHistoryOutcome(ownValue(r, "outcome"));
  const turns = Number(ownValue(r, "turns")) || 1;
  const when = historyTimeLabel(ownValue(r, "last_at") || ownValue(r, "resolved_at"), nowMs);
  return [historyRowTitle(r), historyNoteLine(r), o.line, turns > 1 ? `${turns} turns` : "", when].filter(Boolean).join(", ");
}

const POOL_BRANDS = lookupTable({
  claude: { icon: "provider-claude", company: "Anthropic", name: "Claude" },
  codex: { icon: "provider-codex", company: "OpenAI", name: "Codex" },
  agy: { icon: "provider-agy", company: "Google", name: "Antigravity" },
  jev: { icon: "provider-jev", company: "TypeSafe", name: "Jev" },
});

/** Subscription pool brand (mirrors the PWA System card): icon name, company, display name, tier. */
export function poolBrand(pool) {
  const id = String(ownValue(pool, "id") ?? "").toLowerCase();
  const prov = String(ownValue(pool, "provider") ?? "").toLowerCase();
  const label = String(ownValue(pool, "label") ?? ownValue(pool, "name") ?? id);
  let key = "";
  let tier = "";
  if (prov === "anthropic" || id.startsWith("claude")) {
    key = "claude";
    tier = id.includes("backup") ? "Backup" : "Primary";
  } else if (prov === "openai" || id === "codex") {
    key = "codex";
  } else if (prov === "google" || id.startsWith("antigravity")) {
    key = "agy";
    tier = id.includes("third_party") ? "Claude / GPT" : (id.includes("gemini") ? "Gemini" : "Antigravity");
  } else if (prov === "typesafe" || id === "jev") {
    key = "jev";
    tier = "System One";
  }
  const brand = key ? ownValue(POOL_BRANDS, key) : null;
  return brand
    ? { key, icon: brand.icon, company: brand.company, name: brand.name, tier }
    : { key: "", icon: "", company: "", name: label || "Pool", tier: "" };
}

/** Meter fill level shared by pools, memory and disks: "crit" >= 95, "warn" >= 80. */
export function meterLevel(pct) {
  const n = Number(pct);
  if (!Number.isFinite(n)) return "";
  return n >= 95 ? "crit" : n >= 80 ? "warn" : "";
}

/** Reset countdown for a pool window end (ISO) or a server-provided label. */
export function poolResetLabel(pool, nowMs = Date.now()) {
  const end = ownValue(pool, "window_end");
  const ts = typeof end === "string" ? Date.parse(end) : NaN;
  if (Number.isFinite(ts)) {
    const secs = Math.max(0, Math.round((ts - nowMs) / 1000));
    return secs > 0 ? `resets in ${formatDuration(secs)}` : "resetting";
  }
  const label = ownValue(pool, "reset");
  return typeof label === "string" && label.trim() ? `resets in ${cleanSingleLine(label).slice(0, 24)}` : "";
}

/** One System pool row: brand, bounded percentage, level, reset + note line. */
export function poolRow(pool, nowMs = Date.now()) {
  const raw = ownValue(pool, "used_pct") ?? ownValue(pool, "pct");
  const n = raw === null || raw === undefined || raw === "" ? NaN : Number(raw);
  const hasPct = Number.isFinite(n);
  const pct = hasPct ? Math.min(100, Math.max(0, n)) : 0;
  const note = typeof ownValue(pool, "note") === "string" ? cleanSingleLine(ownValue(pool, "note")).slice(0, 80) : "";
  return {
    id: String(ownValue(pool, "id") ?? ownValue(pool, "name") ?? ""),
    brand: poolBrand(pool),
    hasPct,
    pct,
    pctLabel: hasPct ? `${pct % 1 ? pct.toFixed(1) : pct.toFixed(0)}%` : "active",
    level: hasPct ? meterLevel(pct) : "",
    sub: [poolResetLabel(pool, nowMs), note].filter(Boolean).join(" · "),
  };
}

/** Active Sentry alerts from /api/system incident_watch (same fallbacks as the PWA). */
export function collectActiveAlerts(iw) {
  if (!iw || typeof iw !== "object" || ownValue(iw, "error")) return [];
  const direct = ownValue(iw, "active_alerts");
  if (Array.isArray(direct) && direct.length) return direct.filter((a) => a && typeof a === "object");
  const out = [];
  const biz = ownValue(iw, "businesses");
  for (const b of Array.isArray(biz) ? biz : []) {
    const issues = ownValue(b, "active_issues");
    for (const iss of Array.isArray(issues) ? issues : []) if (iss && typeof iss === "object") out.push(iss);
  }
  return out;
}

/** Honest words for a team whose orchestrator or roles dropped to a bare shell (PWA teamDownNotes). */
export function teamDownNotes(row) {
  const notes = [];
  if (!row || typeof row !== "object") return notes;
  const n = (k) => quietCount(ownValue(row, k));
  if (ownValue(row, "state") === "down" || ownValue(row, "orchestrator_down") === true) {
    notes.push(ownValue(row, "orchestrator_state") === "offline" ? "Orchestrator offline" : "Orchestrator down (bare shell)");
  }
  if (n("shell_count")) notes.push(`${n("shell_count")} role${n("shell_count") === 1 ? "" : "s"} at bare shell`);
  if (n("offline_count") && ownValue(row, "orchestrator_state") !== "offline") notes.push(`${n("offline_count")} offline`);
  if (ownValue(row, "orchestrator_unverified") === true) notes.push("Orchestrator unverified");
  if (n("unverified_count")) notes.push(`${n("unverified_count")} unverified`);
  return notes;
}

const WAITING_PILL_CHARS = 48;

/**
 * The "waiting on you" pill as an answer to "waiting for what?": the first waiting card's subject (`text`), its
 * code with "+N" when more cards wait behind it (`meta`), one spoken sentence (`label`), and the row's `owner`
 * exactly as given, so a tap can open that workspace's card. Every surface reads this one result for what it
 * shows AND for where a tap goes, so a pill is never drawn without its jump or its code. null unless the team's
 * status is waiting on you and it names a card: which teams wait is the server's call, never decided here.
 * A card that is not snoozed leads; without a subject, `text` is "Waiting on you".
 */
export function waitingPill(row) {
  if (teamStatus(row).key !== "waiting_on_you") return null;
  const { cards, total } = teamWaitingCards(row);
  const first = cards.find((c) => !c.snoozed) || cards[0];
  if (!first) return null;
  const whole = first.subject;
  const subject = whole.length > WAITING_PILL_CHARS ? `${whole.slice(0, WAITING_PILL_CHARS - 1).trimEnd()}…` : whole;
  const more = Math.max(0, total - 1);
  return {
    // The card is this team's: a tap opens (owner, code), never the code alone (two workspaces can share one).
    owner: first.owner,
    code: first.code,
    subject,
    more,
    text: subject || "Waiting on you",
    meta: more ? `${first.code} +${more}` : first.code,
    label: `Waiting on you: ${whole ? `${whole} (${first.code})` : first.code}${more ? `, and ${more} more` : ""}`,
  };
}

/**
 * One-line team pulse summary (PWA pulseSummary, as plain text). `active_count` is the team's live
 * agent panes ("N agents", never "N working": "working" names in-flight requests). Shows live state
 * only (never card-churn `N new · N done`); returns `""` when there is nothing beyond the header.
 */
export function pulseSummaryLine(row) {
  if (!row || typeof row !== "object") return "";
  const stats = teamDownNotes(row);
  const n = (k) => quietCount(ownValue(row, k));
  const waiting = waitingPill(row);
  if (waiting) stats.push(waiting.meta);
  if (n("active_count")) stats.push(plural(n("active_count"), "agent"));
  if (ownValue(row, "state") === "moving" && n("open_cards")) stats.push(`${n("open_cards")} card${n("open_cards") === 1 ? "" : "s"}`);
  if (n("blocked_count")) stats.push(`${n("blocked_count")} blocked`);
  const ready = ownValue(row, "queue_ready");
  if (ready === 0 || n("queue_ready")) stats.push(`${n("queue_ready")} ready`);
  if (n("wins_today")) stats.push(`${n("wins_today")} landed`);
  const outcome = ["outcome_line", "headline", "shipped_today"].map((k) => ownValue(row, k)).find((x) => typeof x === "string" && x.trim());
  if (outcome) stats.push(cleanSingleLine(outcome).slice(0, 140));
  return stats.join(" · ");
}

// ---- D248: every configured team is visible; only activity decides active vs standby.

/** Pulse states that put a team in Active (alerting, waiting on the operator, or working). */
export const PULSE_ACTIVE_STATES = new Set(["down", "waiting_on_you", "waiting", "spinning", "stalled", "quota", "moving", "working"]);
const TEAM_OWNER_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
const TEAM_LETTER_RE = /^[A-Z0-9]$/;

function teamOwner(raw) {
  const own = String(raw ?? "").trim().toLowerCase();
  return own && TEAM_OWNER_RE.test(own) && !BADGE_FORBIDDEN_KEYS.has(own) ? own : "";
}

function findWorkspace(owner, workspaces) {
  for (const w of Array.isArray(workspaces) ? workspaces : []) {
    if (w && typeof w === "object" && ownValue(w, "id") === owner) return w;
  }
  return null;
}

function humanizeOwner(owner) {
  return owner.split(/[-_]+/).filter(Boolean).map((w) => w.charAt(0).toUpperCase() + w.slice(1)).join(" ") || owner;
}

/** Active Incident Watch badge on a Pulse row (urgent, watch or a tripped breaker). */
export function pulseIncidentActive(row) {
  const inc = row && typeof row === "object" ? ownValue(row, "incident") : null;
  if (!inc || typeof inc !== "object") return false;
  return quietCount(ownValue(inc, "p0")) > 0 || quietCount(ownValue(inc, "p1")) > 0 || ownValue(inc, "breaker_tripped") === true;
}

/** A Pulse row is active when its state is alerting / waiting / working, or it carries an active incident. */
export function isPulseRowActive(row) {
  if (!row || typeof row !== "object") return false;
  return PULSE_ACTIVE_STATES.has(String(ownValue(row, "state") ?? "").toLowerCase()) || pulseIncidentActive(row);
}

/** Display label: the row's team_label, then the configured workspace label, then a role's team_label, then the humanized id. */
export function teamLabel(owner, { row = null, agents = [], workspaces = [] } = {}) {
  const own = String(owner ?? "");
  const pick = (x) => (typeof x === "string" && x.trim() ? cleanSingleLine(x).slice(0, 40) : "");
  const fromAgent = (Array.isArray(agents) ? agents : []).map((a) => (a && typeof a === "object" ? pick(ownValue(a, "team_label")) : "")).find(Boolean);
  return pick(row && typeof row === "object" ? ownValue(row, "team_label") : "")
    || pick(ownValue(findWorkspace(own, workspaces), "label"))
    || fromAgent
    || humanizeOwner(own) || "Team";
}

/** One-character team monogram: the configured workspace letter, else the id's first letter. */
export function teamLetter(owner, workspaces = []) {
  const own = String(owner ?? "");
  const letter = String(ownValue(findWorkspace(own, workspaces), "letter") ?? "").trim().toUpperCase();
  if (TEAM_LETTER_RE.test(letter)) return letter;
  const first = own.charAt(0).toUpperCase();
  return TEAM_LETTER_RE.test(first) ? first : "?";
}

// ---- System team: the one `kind: "system"` workspace is pinned first and marked `>_`.

const SYSTEM_GLYPH = ">_";

/** The configured System workspace (`kind: "system"`), else null. Older servers send no kind: null. */
export function systemWorkspace(workspaces = []) {
  for (const w of Array.isArray(workspaces) ? workspaces : []) {
    if (w && typeof w === "object" && ownValue(w, "kind") === "system" && teamOwner(ownValue(w, "id"))) return w;
  }
  return null;
}

/** The System workspace id, else "". */
export function systemOwnerId(workspaces = []) {
  const sys = systemWorkspace(workspaces);
  return sys ? teamOwner(ownValue(sys, "id")) : "";
}

/** Prefer a valid explicit team, then System, then the only configured workspace. */
export function defaultComposerOwner(workspaces = [], preferredId = "") {
  const ws = Array.isArray(workspaces) ? workspaces : [];
  const preferred = teamOwner(preferredId);
  if (preferred && ws.some(w => teamOwner(ownValue(w, "id")) === preferred)) return preferred;
  return systemOwnerId(ws) || (ws.length === 1 ? teamOwner(ownValue(ws[0], "id")) : "");
}

/**
 * Validated workspace id when `text` starts with a server-recognized workspace prefix
 * (matches desk_d.PREFIX_HEADER_RE against workspace id + configured aliases only, never display labels).
 */
export function explicitPrefixOwner(text, workspaces = []) {
  const m = String(text ?? "").match(/^\s*([a-z][a-z0-9_-]{1,15})\s*:/i);
  if (!m) return "";
  const tok = m[1].toLowerCase();
  const ws = Array.isArray(workspaces) ? workspaces : [];
  for (const w of ws) {
    if (!w || typeof w !== "object") continue;
    const id = teamOwner(ownValue(w, "id"));
    if (!id) continue;
    if (id === tok) return id;
    const aliases = ownValue(w, "aliases");
    if (Array.isArray(aliases) && aliases.some(a => String(a ?? "").trim().toLowerCase() === tok)) return id;
  }
  return "";
}

/**
 * Resolve payload.owner for composer submit: let a validated typed workspace prefix take
 * precedence over an untouched implicit default, while keeping an explicit user-picked owner
 * so the server still rejects a deliberate pill-vs-prefix mismatch.
 */
export function resolveComposerSubmitOwner({ text = "", selectedOwner = "", ownerUserSet = false, workspaces = [] } = {}) {
  const sel = teamOwner(selectedOwner);
  if (!ownerUserSet && explicitPrefixOwner(text, workspaces)) return "";
  return sel;
}

/** True when `owner` is the System workspace's id. */
export function isSystemOwner(owner, workspaces = []) {
  const id = systemOwnerId(workspaces);
  return Boolean(id) && owner === id;
}

/** { system, rest }: the System workspace (or null) and every other workspace in config order. */
export function orderWorkspaces(workspaces = []) {
  const list = (Array.isArray(workspaces) ? workspaces : []).filter((w) => w && typeof w === "object");
  const system = systemWorkspace(list);
  return { system, rest: list.filter((w) => w !== system) };
}

/** Displayed team mark: the `>_` glyph for System, else the workspace letter monogram. */
export function teamMark(owner, workspaces = []) {
  if (isSystemOwner(owner, workspaces)) return { kind: "glyph", value: SYSTEM_GLYPH };
  return { kind: "letter", value: teamLetter(owner, workspaces) };
}

/** Stable: the System group (by `.owner`) moves to the front and is tagged `isSystem`. */
function pinSystemFirst(groups, workspaces) {
  const id = systemOwnerId(workspaces);
  if (!id) return groups;
  const sys = groups.find((g) => g.owner === id);
  if (!sys) return groups;
  sys.isSystem = true;
  return [sys, ...groups.filter((g) => g !== sys)];
}

/**
 * Calm Balance Deck strip rows: active / alerting teams plus configured priority (`pulse: true`) teams,
 * in Pulse order, so six quiet teams never become six noisy dots while a working non-priority team is
 * never hidden. The System team shows only while active or alerting, and then first. Without
 * workspace config every row is kept.
 */
export function quietStripRows(pulse, workspaces = []) {
  const ws = Array.isArray(workspaces) ? workspaces : [];
  const sysId = systemOwnerId(ws);
  const seen = new Set();
  const out = [];
  for (const row of Array.isArray(pulse) ? pulse : []) {
    if (!row || typeof row !== "object") continue;
    const owner = teamOwner(ownValue(row, "owner"));
    if (!owner || seen.has(owner)) continue;
    const w = findWorkspace(owner, ws);
    // The System team shows only while active or alerting (whatever its pulse flag), and first.
    const priority = owner !== sysId && Boolean(w && (ownValue(w, "pulse") === true || ownValue(w, "show_in_pulse") === true));
    if (ws.length && !priority && !isPulseRowActive(row)) continue;
    seen.add(owner);
    if (owner === sysId) out.unshift(row);
    else out.push(row);
  }
  return out;
}

/**
 * Live Teams rows for the quiet strip expansion: label, tone, concise state line, jump code. A team waiting
 * on the operator carries `waiting` (waitingPill) and its chip reads the blocking card's subject.
 */
export function quietTeamRows(pulse, workspaces = []) {
  return quietStripRows(pulse, workspaces).map((row) => {
    const owner = teamOwner(ownValue(row, "owner"));
    const waiting = waitingPill(row);
    return {
      owner,
      label: teamLabel(owner, { row, workspaces }),
      tone: quietTeamTone(row),
      chip: (waiting && waiting.subject) || teamStatus(row).label,
      waiting,
      line: pulseSummaryLine(row),
      blockingCode: storedCardCode(ownValue(row, "blocking_code")),
      // The workspace that code belongs to: the Pulse row's own owner, exactly as given. A jump to the card
      // needs both; a code alone can be another workspace's card.
      blockingOwner: typeof ownValue(row, "owner") === "string" ? ownValue(row, "owner") : "",
    };
  });
}

const FLEET_ROLE_ORDER = lookupTable({ orchestrator: 0, project_pm: 1, project: 1, standing: 2, task: 3 });

function fleetState(a) {
  return String(ownValue(a, "state") ?? "unknown").toLowerCase();
}

function fleetHasTicket(a) {
  const tm = ownValue(a, "ticket_meta");
  return Boolean(tm && typeof tm === "object" && ownValue(tm, "ticket"));
}

/** A fleet agent counts as live when working/blocked/error/shell or holding a ticket. */
export function isFleetAgentActive(a) {
  const st = fleetState(a);
  return st === "working" || st === "running" || st === "blocked" || st === "error" || st === "shell" || fleetHasTicket(a);
}

/** Bare-shell, offline and unverified standing roles are never "idle / ready". */
export function isFleetAgentDown(a) {
  const st = fleetState(a);
  const role = String(ownValue(a, "role_kind") ?? "standing");
  return st === "shell" || ((st === "offline" || st === "unknown") && role !== "task");
}

/** Orchestrators, Project PMs, standing roles, then tasks; alphabetical inside each tier. */
export function sortFleet(list) {
  const rank = (a) => {
    const r = ownValue(FLEET_ROLE_ORDER, String(ownValue(a, "role_kind") ?? "standing"));
    return r === undefined ? 2 : r;
  };
  return [...(Array.isArray(list) ? list : [])].filter((a) => a && typeof a === "object").sort((a, b) => {
    const d = rank(a) - rank(b);
    if (d) return d;
    return String(a.display_label || a.name || "").localeCompare(String(b.display_label || b.name || ""));
  });
}

function plural(n, one, many = `${one}s`) {
  return `${n} ${n === 1 ? one : many}`;
}

// ---- Team status: five words, one derivation (docs/DESIGN.md "Team status") --------------------

/**
 * The five team states, worst first. That order is the sort order of every Teams list, and each state is
 * always shown as its mark AND its literal words. The server decides which state a team is in
 * (system_status.team_status); the clients only read it.
 */
export const TEAM_STATUSES = Object.freeze([
  Object.freeze({ key: "waiting_on_you", label: "waiting on you", mark: "◆", tone: "waiting", rank: 0 }),
  Object.freeze({ key: "down", label: "down", mark: "×", tone: "down", rank: 1 }),
  Object.freeze({ key: "stalled", label: "stalled", mark: "Ⅱ", tone: "stalled", rank: 2 }),
  Object.freeze({ key: "working", label: "working", mark: "■", tone: "working", rank: 3 }),
  Object.freeze({ key: "quiet", label: "quiet", mark: "□", tone: "quiet", rank: 4 }),
]);
/** No fresh observation: a dash, never a guess at quiet or down. */
export const TEAM_STATUS_UNKNOWN = Object.freeze({ key: "unknown", label: "—", mark: "—", tone: "unknown", rank: 5 });
const TEAM_STATUS_BY_KEY = lookupTable(Object.fromEntries(TEAM_STATUSES.map((s) => [s.key, s])));
// Pulse rows from a server that predates `status`: its older state words, read into the same five.
const LEGACY_PULSE_STATUS = lookupTable({
  waiting_on_you: "waiting_on_you", waiting: "waiting_on_you", down: "down", stalled: "stalled", spinning: "stalled",
  quota: "stalled", moving: "working", working: "working", caught_up: "quiet", quiet: "quiet",
});
const ROLE_STATUS = lookupTable({
  working: "working", running: "working", blocked: "stalled", error: "stalled", shell: "down", offline: "down", finished: "down",
  exited: "down", dead: "down", stopped: "down", idle: "quiet", done: "quiet", waiting: "quiet",
});

export const PRIORITY_MAX_CHARS = 80;
export const PRIORITY_DIM_DAYS = 7;
export const PRIORITY_HIDE_DAYS = 14;

/** One of the five states for a Pulse row, or the unknown dash. `stale` (no fresh snapshot) is always unknown. */
export function teamStatus(row, { stale = false } = {}) {
  if (stale || !row || typeof row !== "object") return TEAM_STATUS_UNKNOWN;
  const key = Object.hasOwn(row, "status")
    ? String(ownValue(row, "status") ?? "")
    : ownValue(LEGACY_PULSE_STATUS, String(ownValue(row, "state") ?? "").toLowerCase()) || "";
  return ownValue(TEAM_STATUS_BY_KEY, key) || TEAM_STATUS_UNKNOWN;
}

/** One role's state in the same words (never "waiting on you": only cards wait on the operator). */
/** A raw role id for people: "personal-orchestrator" -> "Personal orchestrator", "ops_tools" -> "Ops tools". */
export function humanRoleLabel(id) {
  const words = String(id ?? "").trim().replace(/[-_]+/g, " ").replace(/\s+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : "";
}

export function roleStatus(a) {
  const st = fleetState(a);
  const key = ownValue(ROLE_STATUS, st) || "";
  // A task lane that left is done, not down: only an expected role's absence reads as down.
  const task = String(ownValue(a, "role_kind") ?? "standing") === "task";
  return ownValue(TEAM_STATUS_BY_KEY, key === "down" && task ? "quiet" : key) || TEAM_STATUS_UNKNOWN;
}

/** A team's state from its roles alone, for a team the server sent no Pulse row for. */
function statusFromRoles(list) {
  const keys = new Set(list.map((a) => roleStatus(a).key));
  const key = ["down", "stalled", "working", "quiet"].find((k) => keys.has(k));
  return key ? ownValue(TEAM_STATUS_BY_KEY, key) : TEAM_STATUS_UNKNOWN;
}

/** "last seen 4m ago" for an age in seconds; "" when the age is not a number >= 0. */
export function lastSeenText(ageSec) {
  if (typeof ageSec !== "number" || !Number.isFinite(ageSec) || ageSec < 0) return "";
  const m = Math.floor(ageSec / 60);
  if (m < 1) return "last seen just now";
  return `last seen ${m < 60 ? `${m}m` : m < 1440 ? `${Math.floor(m / 60)}h` : `${Math.floor(m / 1440)}d`} ago`;
}

/**
 * The operator's one-line priority on a Pulse row, or null when unset:
 * { text, ageDays, ageText ("today", "2d"), dim (7 days and older), hidden (14 days and older: left off the
 * closed row), renewable (dim: "Keep this week" is offered) }. A line with no readable age reads as dim.
 * Age only ever changes how the line is drawn, never a team's status.
 */
export function teamPriority(row) {
  const raw = row && typeof row === "object" ? ownValue(row, "priority") : null;
  if (!raw || typeof raw !== "object") return null;
  const text = cleanSingleLine(String(ownValue(raw, "text") ?? "")).slice(0, PRIORITY_MAX_CHARS);
  if (!text) return null;
  const age = ownValue(raw, "age_seconds");
  const ageDays = typeof age === "number" && Number.isFinite(age) && age >= 0 ? Math.floor(age / 86400) : null;
  const dim = ageDays === null || ageDays >= PRIORITY_DIM_DAYS;
  return {
    text, ageDays, ageText: ageDays === null ? "" : (ageDays === 0 ? "today" : `${ageDays}d`),
    dim, hidden: ageDays !== null && ageDays >= PRIORITY_HIDE_DAYS, renewable: dim,
  };
}

/**
 * What a team is waiting on the operator for: its open Decision and Action cards as the server listed them
 * (`waiting_cards`), each { owner, code, kind, snoozed, subject, text }. `owner` is the row's own, exactly as
 * given, so a tap opens that workspace's card. An older server names one blocking card at most.
 */
export function teamWaitingCards(row) {
  if (!row || typeof row !== "object") return { cards: [], total: 0 };
  const owner = typeof ownValue(row, "owner") === "string" ? ownValue(row, "owner") : "";
  const listed = ownValue(row, "waiting_cards");
  const cards = [];
  const push = (code, subject, kind, snoozed) => {
    const c = storedCardCode(code);
    if (!c) return;
    const whole = typeof subject === "string" ? cleanSingleLine(subject).slice(0, 140) : "";
    cards.push({ owner, code: c, kind: kind === "action" ? "action" : "decision", snoozed: snoozed === true, subject: whole, text: whole || c });
  };
  if (Array.isArray(listed)) {
    for (const card of listed) {
      if (card && typeof card === "object") push(ownValue(card, "code"), ownValue(card, "subject"), ownValue(card, "kind"), ownValue(card, "snoozed"));
    }
    return { cards, total: Math.max(cards.length, quietCount(ownValue(row, "waiting_count"))) };
  }
  const legacy = String(ownValue(row, "state") ?? "").toLowerCase();
  if (legacy === "waiting_on_you" || legacy === "waiting") push(ownValue(row, "blocking_code"), ownValue(row, "blocking_subject"), "decision", false);
  return { cards, total: Math.max(cards.length, cards.length ? quietCount(ownValue(row, "open_cards")) : 0) };
}

function elapsedText(sec) {
  const m = Math.floor(sec / 60);
  if (m < 1) return "<1m";
  if (m < 60) return `${m}m`;
  return m < 1440 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${Math.floor(m / 1440)}d`;
}

// A bare shell runs no model: it says so in the mark's place.
const SHELL_MARK = Object.freeze({ key: "shell", label: "Shell, no agent running", word: "shell", effort: "", color: "" });

export const IDLE_FRESH_SEC = 2 * 3600;
export const IDLE_TODAY_SEC = 24 * 3600;
export const IDLE_FUTURE_SKEW_SEC = 300;

/** Short idle age: "<1m", "18m", "3h", "4d", "2w"; "—" when the age is not a finite number >= 0. */
export function formatShortIdleAge(ageSec) {
  if (typeof ageSec !== "number" || !Number.isFinite(ageSec) || ageSec < 0) return "—";
  if (ageSec < 60) return "<1m";
  if (ageSec < 3600) return `${Math.floor(ageSec / 60)}m`;
  if (ageSec < 86400) return `${Math.floor(ageSec / 3600)}h`;
  if (ageSec < 14 * 86400) return `${Math.floor(ageSec / 86400)}d`;
  return `${Math.floor(ageSec / (7 * 86400))}w`;
}

/**
 * Recency of one idle agent from its own `state_since_ts` (epoch seconds):
 * { tier: "fresh" | "today" | "cold" | "unknown", ageSec, label, activeToday }.
 * Missing, non-numeric, <= 0 or more than 5 minutes in the future reads "unknown" / "—" (never a fake "0m");
 * smaller forward clock skew clamps to age 0.
 */
export function classifyIdleRecency(agent, nowSec) {
  const unknown = { tier: "unknown", ageSec: null, label: "—", activeToday: false };
  const ts = ownValue(agent, "state_since_ts");
  if (typeof ts !== "number" || !Number.isFinite(ts) || ts <= 0) return unknown;
  if (typeof nowSec !== "number" || !Number.isFinite(nowSec) || nowSec <= 0) return unknown;
  const diff = nowSec - ts;
  if (diff < -IDLE_FUTURE_SKEW_SEC) return unknown;
  const ageSec = Math.max(0, Math.floor(diff));
  const tier = ageSec < IDLE_FRESH_SEC ? "fresh" : (ageSec < IDLE_TODAY_SEC ? "today" : "cold");
  return { tier, ageSec, label: formatShortIdleAge(ageSec), activeToday: tier !== "cold" };
}

/** A ticket takes the age slot, but the quiet duration still drives ordering and the team summary. */
export function roleRowModel(a, nowSec = Date.now() / 1000) {
  const status = roleStatus(a);
  const tm = ownValue(a, "ticket_meta");
  const ticket = tm && typeof tm === "object" ? String(ownValue(tm, "ticket") ?? "") : "";
  const recency = status.key === "quiet" ? classifyIdleRecency(a, nowSec) : null;
  const isIdleAge = !ticket && recency?.ageSec != null;
  let meta = isIdleAge ? recency.label : ticket;
  if (!ticket && !recency && status.key !== "unknown") {
    const since = [ownValue(a, "working_started_at"), ownValue(a, "state_since_ts")]
      .find((ts) => typeof ts === "number" && Number.isFinite(ts) && ts > 0 && ts <= nowSec);
    if (since !== undefined) meta = elapsedText(nowSec - since);
  }
  return {
    name: String(ownValue(a, "name") ?? ""),
    label: String(ownValue(a, "display_label") || ownValue(a, "name") || "Role"),
    status, mark: fleetProviderKey(a) === "shell" ? SHELL_MARK : providerMark(a, { live: true, showEffort: false }), meta, isIdleAge,
    idleTier: recency?.tier ?? "", idleAgeSec: recency?.ageSec ?? null,
    ticketUrl: ticket && tm ? String(ownValue(tm, "ticket_url") ?? "") : "",
    agent: a,
  };
}

/**
 * Live > Teams as one list, the same on the phone and in Herdr: { teams, activeCount, reported }.
 * Every configured workspace is listed (a team that has reported nothing is a dash, never a gap), plus any
 * team the fleet or Pulse names. Teams sort worst state first, then by name; the System team keeps its mark
 * and sorts like the rest. `activeCount` is the number of teams with a working agent.
 *
 * A team: { owner, teamName, letter, isSystem, pulse, size, status, working, roster, line, priority, cards,
 * moreCards, active, quiet, quietTier, quietAgeText }.
 *  - `line`: "1 of 5 agents · working" (working roles over the roster), or "— · last seen 4m ago" / "—" when
 *    the team (or the whole snapshot: `staleAgeSec`) has no fresh observation.
 *  - Quiet teams show the shortest known quiet duration ("0 of 2 agents · quiet · 14m").
 *  - `cards`: what it waits on the operator for (teamWaitingCards); `moreCards` counts those not listed.
 *  - `active`: role rows that are down, stalled or working, in that order; `quiet`: every other role.
 */
export function fleetByTeam(fleet, pulse = [], { teamOrder = [], workspaces = [], nowSec = Date.now() / 1000, staleAgeSec = null } = {}) {
  const sysId = systemOwnerId(workspaces);
  const stale = staleAgeSec !== null;
  const groups = new Map();
  for (const a of Array.isArray(fleet) ? fleet : []) {
    if (!a || typeof a !== "object") continue;
    const own = teamOwner(ownValue(a, "owner")) || "other";
    if (!groups.has(own)) groups.set(own, []);
    groups.get(own).push(a);
  }
  const pulseBy = new Map();
  for (const row of Array.isArray(pulse) ? pulse : []) {
    if (!row || typeof row !== "object") continue;
    const own = teamOwner(ownValue(row, "owner"));
    if (own && !pulseBy.has(own)) pulseBy.set(own, row);
  }
  const pulsePriority = new Set(
    (Array.isArray(workspaces) ? workspaces : [])
      .filter((w) => w && typeof w === "object" && ownValue(w, "pulse") === true)
      .map((w) => teamOwner(ownValue(w, "id")))
      .filter(Boolean)
  );
  const configured = [
    ...(Array.isArray(teamOrder) ? teamOrder : []),
    ...(Array.isArray(workspaces) ? workspaces : []).map((w) => (w && typeof w === "object" ? ownValue(w, "id") : "")),
  ].map(teamOwner).filter(Boolean);
  const owners = [...new Set([...configured, ...groups.keys(), ...pulseBy.keys()])];
  const metaByOwner = new Map();
  const teams = owners.map((owner) => {
    const list = sortFleet(groups.get(owner) || []);
    const p = pulseBy.get(owner) || null;
    const status = stale ? TEAM_STATUS_UNKNOWN : (p ? teamStatus(p) : statusFromRoles(list));
    const counted = (key, fallback) => {
      const n = p ? ownValue(p, key) : undefined;
      return typeof n === "number" && Number.isFinite(n) && n >= 0 ? Math.floor(n) : fallback;
    };
    const working = counted("active_count", list.filter((a) => fleetState(a) === "working" || fleetState(a) === "running").length);
    const roster = Math.max(working, counted("roster_count", list.length));
    const seen = p ? ownValue(p, "seen_ts") : null;
    const seenKnown = typeof seen === "number" && Number.isFinite(seen) && seen > 0;
    const seenAge = stale ? staleAgeSec : (seenKnown ? Math.max(0, nowSec - seen) : NaN);
    const waiting = stale ? { cards: [], total: 0 } : teamWaitingCards(p);
    // A stale snapshot says nothing about a role either: no status words and no "N quiet" from old readings.
    const rows = stale ? [] : list.map((a) => roleRowModel(a, nowSec));
    const active = rows.filter((r) => r.status.rank <= 3).sort((a, b) => a.status.rank - b.status.rank);
    const quiet = rows.filter((r) => r.status.key === "quiet").sort((a, b) =>
      (a.idleAgeSec ?? Infinity) - (b.idleAgeSec ?? Infinity) || a.label.localeCompare(b.label));
    const unknown = rows.filter((r) => r.status.key === "unknown").sort((a, b) => a.label.localeCompare(b.label));
    // Known ages sort first, so the first role is the last one to go quiet.
    const latest = status.key === "quiet" && quiet[0]?.idleAgeSec != null ? quiet[0] : null;
    const quietAgeText = latest ? formatShortIdleAge(latest.idleAgeSec) : "";
    const line = status.key === "unknown"
      ? ["—", lastSeenText(seenAge)].filter(Boolean).join(" · ")
      : [roster ? `${working} of ${plural(roster, "agent")}` : "", status.label, quietAgeText].filter(Boolean).join(" · ");
    // A team with known roster that stopped answering (!stale && roster > 0) sorts above quiet teams (3.5)
    // so an unreachable busy team never sinks behind idle workspaces; unobserved 0-roster teams stay 5.
    const sortRank = status.key === "unknown" && !stale && roster > 0 ? 3.5 : status.rank;
    metaByOwner.set(owner, {
      sortRank,
      pri: pulsePriority.has(owner) ? 0 : 1,
      quietAge: latest ? latest.idleAgeSec : Infinity,
    });
    return {
      owner, teamName: teamLabel(owner, { row: p, agents: list, workspaces }), letter: teamLetter(owner, workspaces),
      isSystem: Boolean(sysId) && owner === sysId, pulse: p, size: list.length, status, working, roster, line,
      priority: teamPriority(p), cards: waiting.cards, moreCards: Math.max(0, waiting.total - waiting.cards.length),
      active, quiet, unknown, quietTier: latest?.idleTier ?? "", quietAgeText,
      incident: stale ? null : teamIncident(p),
    };
  });
  teams.sort((a, b) => {
    const ma = metaByOwner.get(a.owner);
    const mb = metaByOwner.get(b.owner);
    return (ma.sortRank - mb.sortRank)
      || (ma.pri - mb.pri)
      || (ma.quietAge - mb.quietAge)
      || a.teamName.localeCompare(b.teamName)
      || a.owner.localeCompare(b.owner);
  });
  return {
    teams,
    activeCount: stale ? 0 : teams.filter((t) => t.working > 0).length,
    reported: teams.some((t) => t.size || t.pulse),
  };
}

/**
 * A team's Incident Watch badge from its Pulse row (system_status.incident_badge): { p0, p1, breakerTripped, total,
 * level, label, firstCardCode } while it has an urgent or watch alert or a tripped breaker, else null.
 * firstCardCode is "" unless the stored code passes storedCardCode(); it is the team's own card, never another's.
 */
export function teamIncident(p) {
  const inc = p && typeof p === "object" ? ownValue(p, "incident") : null;
  if (!inc || typeof inc !== "object") return null;
  const p0 = quietCount(ownValue(inc, "p0")), p1 = quietCount(ownValue(inc, "p1"));
  const breakerTripped = ownValue(inc, "breaker_tripped") === true;
  if (!(p0 > 0 || p1 > 0 || breakerTripped)) return null;
  const label = [p0 ? `${p0} urgent` : "", p1 ? `${p1} watch` : ""].filter(Boolean).join(" · ");
  return {
    p0, p1, breakerTripped, total: p0 + p1, level: p0 > 0 ? "crit" : "warn",
    label: label ? `${label} alert${p0 + p1 === 1 ? "" : "s"}${breakerTripped ? " · breaker tripped" : ""}` : "Incident breaker tripped",
    firstCardCode: storedCardCode(ownValue(inc, "first_steer_code")),
  };
}

const SHELL_APP_NAMES = new Set(["bash", "sh", "zsh", "dash", "fish", "ksh"]);
const PROVIDER_APP_KEYS = lookupTable({ claude: "claude", "claude-code": "claude", codex: "codex", antigravity: "agy", agy: "agy", gemini: "gemini", "gemini-cli": "gemini", jev: "jev" });

/** Provider mark key for a role: "claude" | "codex" | "agy" | "shell" | "" (unknown runtime). */
export function fleetProviderKey(a) {
  const app = String(ownValue(a, "app") ?? "").trim().toLowerCase().split("/").pop().replace(/^-+/, "");
  if (fleetState(a) === "shell" || SHELL_APP_NAMES.has(app)) return "shell";
  const model = ownValue(a, "model");
  return (typeof model === "string" ? modelProviderKey(model) : "") || ownValue(PROVIDER_APP_KEYS, app) || "";
}

/** Incident Watch health line for Host Vitals: { text, level: "" | "warn" | "crit" }. */
export function incidentWatchLine(iw) {
  if (!iw || typeof iw !== "object") return { text: "Not enabled", level: "" };
  if (ownValue(iw, "present") === false) return { text: "Not enabled", level: "" };
  if (ownValue(iw, "error")) return { text: "Unreadable", level: "warn" };
  const list = Array.isArray(ownValue(iw, "businesses")) ? ownValue(iw, "businesses") : [];
  if (!list.length) {
    const st = String(ownValue(iw, "status") ?? "");
    return { text: st === "ok" ? "Healthy" : "No polls yet", level: "" };
  }
  const hard = [];
  const soft = [];
  let crit = false;
  for (const b of list) {
    const label = String(ownValue(b, "label") ?? ownValue(b, "business") ?? "");
    const p0 = quietCount(ownValue(b, "active_p0"));
    const p1 = quietCount(ownValue(b, "active_p1"));
    if (p0) {
      crit = true;
      hard.push(`${label} ${p0 > 1 ? `${p0} urgent alerts` : "urgent alert"}`);
    }
    if (ownValue(b, "breaker_tripped") === true) hard.push(`${label} breaker tripped`);
    if (ownValue(b, "last_run_ok") === false) hard.push(`${label} poll failed`);
    if (ownValue(b, "stale") === true) hard.push(`${label} stale`);
    if (p1) soft.push(`${label} ${p1} watch alert${p1 === 1 ? "" : "s"}`);
  }
  if (hard.length) return { text: hard.concat(soft).join(" · "), level: crit ? "crit" : "warn" };
  return { text: soft.length ? soft.join(" · ") : "Healthy", level: soft.length ? "warn" : "" };
}

// ---- Two doors: You + Fleet (scoped alerts, Fleet tabs, vitals, playbook groups) ----------------------
// Beyond Home there are two fixed doors whose names never change. You = the operator's own things (Later,
// History, Settings). Fleet = one tab row, Agents | Machine, and it always opens on Agents: Agents is one card
// per workspace (its team, priority, agents and in-flight Working rows); Machine is Alerts, the vitals band,
// Host, Watchers and Playbooks. Server alerts keep their `fleet` / `machine` scopes; Live's level (every server
// alert) and Playbooks' level (a routine that needs care) both colour the Fleet dot. Older servers send no
// alert_scopes, so every helper below falls back to classifying the alert text the same way system_status.py
// does. Every older view name (activity, live, playbooks, system, settings, ...) still resolves (doorForView).

export const FLEET_TABS = Object.freeze(["agents", "machine"]);
export const YOU_SECTIONS = Object.freeze(["later", "history", "settings"]);
const SYSTEM_LEVEL_RANK = Object.freeze({ ok: 0, warn: 1, crit: 2 });
export const ROUTINE_CARE_STATUSES = Object.freeze(["error", "ambiguous", "timeout", "kill-failed", "mismatch"]);

function systemLevel(raw) {
  return raw === "crit" || raw === "warn" ? raw : "ok";
}

function worseLevel(a, b) {
  return SYSTEM_LEVEL_RANK[b] > SYSTEM_LEVEL_RANK[a] ? b : a;
}

/** Fallback scope for one alert string from an older payload without alert_scopes. */
export function classifyAlertText(text) {
  const s = String(text ?? "");
  // Watcher health (breaker, failed / stale poll, uncertain sends) is Machine even though it names a business.
  if (/incident (?:watch|breaker)/i.test(s)) return "machine";
  if (/^Blocked:/.test(s) || /orchestrator (?:down|offline|unverified)/i.test(s) || /at bare shell/i.test(s) || /\b(?:urgent|watch) alerts?\b/i.test(s)) {
    return "fleet";
  }
  return "machine";
}

/**
 * Split /api/system alerts into { fleet: [{ text, level }], machine: [...], levelFleet, levelMachine, level,
 * levelLive, levelPlaybooks }. Every server alert is Live's; Playbooks only warns for a routine needing care.
 */
export function scopeAlerts(data) {
  const alerts = Array.isArray(ownValue(data, "alerts")) ? ownValue(data, "alerts") : [];
  const levels = Array.isArray(ownValue(data, "alert_levels")) ? ownValue(data, "alert_levels") : [];
  const scopesRaw = ownValue(data, "alert_scopes");
  const scopes = Array.isArray(scopesRaw) && scopesRaw.length === alerts.length ? scopesRaw : null;
  const out = { fleet: [], machine: [], levelFleet: "ok", levelMachine: "ok", level: "ok" };
  alerts.forEach((raw, i) => {
    const text = cleanSingleLine(String(raw ?? "")).slice(0, 200);
    if (!text) return;
    const level = levels[i] === "crit" ? "crit" : "warn";
    const given = scopes ? scopes[i] : "";
    const scope = given === "fleet" || given === "machine" ? given : classifyAlertText(text);
    out[scope].push({ text, level });
    if (scope === "fleet") out.levelFleet = worseLevel(out.levelFleet, level);
    else out.levelMachine = worseLevel(out.levelMachine, level);
  });
  // Every active Incident Watch alert (what Needs you lists) colours Fleet too, even on a payload whose alert
  // lines miss it, so no dot, count or line is calmer than Needs you.
  for (const a of collectActiveAlerts(ownValue(data, "incident_watch"))) {
    out.levelFleet = worseLevel(out.levelFleet, ownValue(a, "severity_label") === "urgent" ? "crit" : "warn");
  }
  // A server-computed per-job level wins only when it is louder (it may count alerts we never saw).
  out.levelFleet = worseLevel(out.levelFleet, systemLevel(ownValue(data, "level_fleet")));
  out.levelMachine = worseLevel(out.levelMachine, systemLevel(ownValue(data, "level_machine")));
  out.level = worseLevel(worseLevel(out.levelFleet, out.levelMachine), systemLevel(ownValue(data, "level")));
  out.levelLive = out.level;
  out.levelPlaybooks = playbooksLevel(data);
  return out;
}

/** Trigger of one playbook row: "on-demand" (e.g. the Catch me up button) or "schedule". */
export function routineTrigger(r) {
  const t = String(ownValue(r, "trigger") ?? "").trim().toLowerCase();
  return t === "on-demand" || t === "catchup-button" ? "on-demand" : "schedule";
}

/** Playbooks segment level: warn while any enabled routine's last run needs care, else ok. */
export function playbooksLevel(data) {
  const list = Array.isArray(ownValue(data, "routines")) ? ownValue(data, "routines") : [];
  return list.some((r) => r && typeof r === "object" && ownValue(r, "enabled") === true
    && ROUTINE_CARE_STATUSES.includes(String(ownValue(r, "status") ?? ""))) ? "warn" : "ok";
}

const YOU_VIEW_NAMES = Object.freeze({
  you: "later", later: "later", history: "history", settings: "settings",
});
const FLEET_VIEW_NAMES = Object.freeze({
  fleet: "agents", agents: "agents", working: "agents", teams: "agents", system: "agents",
  machine: "machine", live: "machine", playbooks: "machine", alerts: "machine",
});

/**
 * Which door (and which place behind it) a view name opens: { door: "you" | "fleet" | "", tab }.
 * You's tab is "later" | "history" | "settings"; Fleet's is "agents" | "machine". Current names ("you",
 * "you:history", "fleet:machine", "agents", "machine") and every older one resolve, with or without the old
 * "system:" prefix: activity[:working] → Fleet › Agents, activity:later → You, activity:history → You › History,
 * live / playbooks → Fleet › Machine, system / fleet → Fleet › Agents (no smart landing), settings → You ›
 * Settings. Anything else (deck, actions, junk) is { door: "", tab: "" }.
 */
export function doorForView(view) {
  const parts = String(view ?? "").trim().toLowerCase().replace(/^system:/, "").split(":");
  const head = parts[0], sub = parts[1] || "";
  const none = { door: "", tab: "" };
  if (head === "activity") {
    if (!sub || sub === "working") return { door: "fleet", tab: "agents" };
    return sub === "later" || sub === "history" ? { door: "you", tab: sub } : none;
  }
  if (head === "you") return { door: "you", tab: YOU_SECTIONS.includes(sub) ? sub : "later" };
  if (head === "fleet" && FLEET_TABS.includes(sub)) return { door: "fleet", tab: sub };
  if (Object.prototype.hasOwnProperty.call(YOU_VIEW_NAMES, head)) return { door: "you", tab: YOU_VIEW_NAMES[head] };
  if (Object.prototype.hasOwnProperty.call(FLEET_VIEW_NAMES, head)) return { door: "fleet", tab: FLEET_VIEW_NAMES[head] };
  return none;
}

/** Fleet's tab for a view name ("agents" | "machine"), else "". */
export function fleetTabFromView(view) {
  const d = doorForView(view);
  return d.door === "fleet" ? d.tab : "";
}

/** The Fleet dot's level: the louder of Live (every server alert) and Playbooks (a routine needing care). */
export function fleetLevel(data) {
  if (!data || typeof data !== "object") return "ok";
  const s = scopeAlerts(data);
  return worseLevel(s.levelLive, s.levelPlaybooks);
}

/** Alerts behind the pill: every Live alert line plus each enabled routine whose last run needs care. */
export function systemAlertCount(data) {
  if (!data || typeof data !== "object") return 0;
  const s = scopeAlerts(data);
  const list = Array.isArray(ownValue(data, "routines")) ? ownValue(data, "routines") : [];
  const care = list.filter((r) => r && typeof r === "object" && ownValue(r, "enabled") === true
    && ROUTINE_CARE_STATUSES.includes(String(ownValue(r, "status") ?? ""))).length;
  return Math.max(s.fleet.length + s.machine.length, needsYouModel(data).count) + care;
}

/**
 * The Fleet door (a header pill on the phone, the Agents · Machine jobs on Desktop): its label never changes;
 * only its dot does. { label: "Fleet", level, alerts, aria }.
 */
export function fleetDoorState(data) {
  const level = fleetLevel(data);
  const alerts = level === "ok" ? 0 : systemAlertCount(data);
  const aria = level === "ok" ? "Fleet: agents and machine"
    : `Fleet: ${alerts ? plural(alerts, "alert") : "the machine"} ${level === "crit" ? "urgent" : "needs a look"}`;
  return { label: "Fleet", level, alerts, aria };
}

/** The You door: its label never changes; a count shows only while Later (saved actions + snoozed) is not empty. */
export function youDoorState(activity) {
  const n = Number(activity && typeof activity === "object" ? ownValue(activity, "later") : 0);
  const count = Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
  return { label: "You", count, aria: count ? `You: ${count} saved for later` : "You: later, history and settings" };
}

/**
 * The one line at the top of Fleet › Agents while anything alerts: { level, text } or null when calm.
 * A tap opens Machine, where every alert and its actions live.
 */
export function fleetAlertLine(data) {
  const level = fleetLevel(data);
  if (level === "ok") return null;
  const s = scopeAlerts(data);
  const n = systemAlertCount(data);
  const inc = needsYouModel(data).rows.find((r) => r.incident)?.incident;
  const first = [...s.machine, ...s.fleet].sort((a, b) => SYSTEM_LEVEL_RANK[b.level] - SYSTEM_LEVEL_RANK[a.level])[0]
    || (inc && { text: `${[inc.business_label || inc.business, inc.short_id].filter(Boolean).map(String).join(" · ") || "Sentry"} `
      + `${inc.severity_label === "urgent" ? "urgent" : "watch"} alert` });
  const lead = n ? plural(n, "alert") : "Machine needs a look";
  return { level, count: n, text: first && n ? `${lead} · ${first.text}` : lead };
}

/**
 * Fleet › Agents: one card per workspace. `teams` is fleetByTeam().teams (worst state first); `waiting` is the
 * Working list. Each card is { owner, team (or null), working: [rows] }: a team keeps its place, and its own
 * in-flight rows ride inside its card. A workspace with rows in flight but no team row gets its own card first.
 * Paused waits (`steer ack --until`, splitWorkingRows) come back apart as `waits`, for one Waiting card below.
 */
export function agentsCards(teams, waiting, { nowMs = Date.now(), workspaces = [], fresh = true } = {}) {
  const split = splitWorkingRows(waiting, nowMs, { fresh });
  const groups = groupWaitingByOwner(split.active, { workspaces });
  const byOwner = new Map(groups.map((g) => [g.owner, g.items]));
  const list = Array.isArray(teams) ? teams.filter((t) => t && typeof t === "object" && t.owner) : [];
  const known = new Set(list.map((t) => t.owner));
  const extra = groups.filter((g) => !known.has(g.owner)).map((g) => ({ owner: g.owner, team: null, working: g.items }));
  const cards = list.map((team, idx) => {
    const ownWorking = byOwner.get(team.owner) || [];
    let shown = team;
    let sortRank = team.status?.rank;
    // A quiet team with active In Flight work directly inside the same card shows the working (violet) mark
    // and an honest "N in flight" line instead of contradicting the In Flight block with a grey "quiet" head.
    if (ownWorking.length > 0 && team.status && team.status.key === "quiet") {
      const rosterCount = typeof team.roster === "number" && Number.isFinite(team.roster) ? team.roster : 0;
      const workingCount = typeof team.working === "number" && Number.isFinite(team.working) ? team.working : 0;
      const line = rosterCount
        ? `${workingCount} of ${plural(rosterCount, "agent")} · ${ownWorking.length} in flight`
        : `${ownWorking.length} in flight`;
      shown = { ...team, status: TEAM_STATUS_BY_KEY.working, line, quietTier: "", quietAgeText: "" };
      sortRank = TEAM_STATUS_BY_KEY.working.rank;
    } else if (ownWorking.length > 0 && team.status && team.status.key === "unknown") {
      // An unreachable/unknown team with active In Flight work keeps its honest unknown mark (never faking
      // agent observation) while sorting in the working tier ahead of quiet teams.
      const baseLine = typeof team.line === "string" && team.line ? team.line : "—";
      shown = { ...team, line: `${baseLine} · ${ownWorking.length} in flight` };
      sortRank = TEAM_STATUS_BY_KEY.working.rank;
    } else if (team.status && team.status.key === "unknown" && typeof team.roster === "number" && team.roster > 0) {
      sortRank = 3.5;
    }
    return { owner: team.owner, team: shown, working: ownWorking, _idx: idx, _sortRank: sortRank };
  });
  cards.sort((a, b) => {
    const ra = a._sortRank;
    const rb = b._sortRank;
    if (typeof ra === "number" && typeof rb === "number" && ra !== rb) return ra - rb;
    return a._idx - b._idx;
  });
  return {
    cards: [...extra, ...cards.map(({ owner, team, working: w }) => ({ owner, team, working: w }))],
    waits: split.waiting,
  };
}

/**
 * Fleet strip parts: { teams, working, blocked, down, teamsLabel, countsLabel }. D248: `teams` counts the
 * union of fleet owners and Pulse owners, i.e. exactly the Active + Standby team tiles below it.
 */
export function fleetStripParts(data) {
  const fleet = Array.isArray(ownValue(data, "fleet")) ? ownValue(data, "fleet") : [];
  const pulse = Array.isArray(ownValue(data, "pulse")) ? ownValue(data, "pulse") : [];
  const teams = new Set();
  let working = 0;
  let blocked = 0;
  let down = 0;
  for (const a of fleet) {
    if (!a || typeof a !== "object") continue;
    teams.add(teamOwner(ownValue(a, "owner")) || "other");
    const st = String(ownValue(a, "state") ?? "").toLowerCase();
    if (st === "working" || st === "running") working += 1;
    else if (st === "blocked" || st === "error") blocked += 1;
    else if (st === "shell" || (st === "offline" && ownValue(a, "role_kind") === "orchestrator")) down += 1;
  }
  for (const row of pulse) {
    const own = row && typeof row === "object" ? teamOwner(ownValue(row, "owner")) : "";
    if (own) teams.add(own);
  }
  const counts = [plural(working, "agent")];
  if (blocked) counts.push(`${blocked} blocked`);
  if (down) counts.push(`${down} down`);
  return {
    teams: teams.size, working, blocked, down,
    teamsLabel: `${teams.size} team${teams.size === 1 ? "" : "s"}`,
    countsLabel: counts.join(" · "),
  };
}

/** One calm Fleet strip line: "3 teams · 4 agents · 1 blocked · 1 down". */
export function fleetStripSummary(data) {
  const p = fleetStripParts(data);
  return `${p.teamsLabel} · ${p.countsLabel}`;
}

export const TILE_GROUPS = Object.freeze([
  Object.freeze({ id: "capacity", label: "Capacity" }),
  Object.freeze({ id: "host", label: "Host" }),
  Object.freeze({ id: "routines", label: "Routines" }),
  Object.freeze({ id: "watchers", label: "Watchers" }),
  Object.freeze({ id: "service", label: "Steer service" }),
  Object.freeze({ id: "other", label: "Other boxes" }),
]);
export const TILE_LEVELS = Object.freeze(["ok", "warn", "crit", "unknown"]);
const TILE_PROVIDER_ICONS = Object.freeze({ claude: "provider-claude", codex: "provider-codex", agy: "provider-agy", jev: "provider-jev" });
export const MAX_TILES = 96;

function tileText(raw, max) {
  return cleanSingleLine(typeof raw === "string" || typeof raw === "number" ? String(raw) : "").slice(0, max);
}

const TILE_ACTION_OWNER_RE = /^[a-z][a-z0-9-]{0,23}$/;
export const TILE_PREFILL_MAX = 200;

/**
 * HS231: the only tile action is a read-only "steer" nudge that pre-fills the Brain Dump composer:
 * { kind: "steer", label, owner, prefill }. Own properties only, bounded strings; anything else is null.
 * The prefill keeps its trailing space (the cursor lands after "Routine x (skill): ").
 */
export function normalizeTileAction(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  if (ownValue(raw, "kind") !== "steer") return null;
  const owner = ownValue(raw, "owner");
  const prefillRaw = ownValue(raw, "prefill");
  if (typeof owner !== "string" || !TILE_ACTION_OWNER_RE.test(owner) || BADGE_FORBIDDEN_KEYS.has(owner)) return null;
  if (typeof prefillRaw !== "string") return null;
  const prefill = prefillRaw
    .replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]+/g, " ")
    .replace(/ {2,}/g, " ")
    .replace(/^ +/, "")
    .slice(0, TILE_PREFILL_MAX);
  if (!prefill.trim()) return null;
  const label = tileText(ownValue(raw, "label"), 24) || "Steer routine";
  return { kind: "steer", label, owner, prefill };
}

/**
 * Merge a tile prefill into the composer draft without losing work: an empty draft (or one that is
 * only an earlier routine prefill) becomes the prefill; a real draft keeps its text and gets the
 * prefill on a new line; a draft that already ends with this prefill is left as is.
 */
export function mergeComposerPrefill(draft, prefill) {
  const p = String(prefill ?? "");
  const d = String(draft ?? "");
  if (!p.trim()) return d;
  if (!d.trim() || /^Routine [a-z0-9][a-z0-9-]{0,47} \([^()\n]{0,80}\): ?$/.test(d)) return p;
  if (d.endsWith(p) || d.trimEnd().endsWith(p.trimEnd())) return d;
  return `${d.replace(/\s+$/, "")}\n${p}`;
}

function tilePctOrNull(raw) {
  const n = raw === null || raw === undefined || raw === "" || typeof raw === "boolean" ? NaN : Number(raw);
  return Number.isFinite(n) ? Math.min(100, Math.max(0, n)) : null;
}

export function quotaDisplay(remaining, limitReached = false) {
  if (!Number.isFinite(remaining) || remaining < 0 || remaining > 1) {
    return limitReached ? { used_pct: null, used: "Exhausted", left: "exhausted", exhausted: true } : null;
  }
  const exhausted = limitReached || remaining === 0;
  const used_pct = remaining === 0 ? 100 : (1000 - Math.max(1, Math.ceil(remaining * 1000 - 1e-12))) / 10;
  const left = exhausted ? "exhausted" : remaining < 0.01 ? "<1% left" : `${Math.floor(remaining * 100 + 1e-13)}% left`;
  return { used_pct, used: `${used_pct}%`, left, exhausted };
}

/** HS262: bounded multi-tank segments ({kind, pct, pace_pct, label, sub}); null unless 2..6 are valid. */
export function normalizeTileSegments(raw) {
  if (!Array.isArray(raw)) return null;
  const out = [];
  for (const seg of raw) {
    if (out.length >= 6) break;
    if (!seg || typeof seg !== "object" || Array.isArray(seg)) continue;
    const kind = ownValue(seg, "kind");
    if (kind !== "active" && kind !== "reserve") continue;
    out.push({
      kind,
      pct: tilePctOrNull(ownValue(seg, "pct")) ?? 0,
      pace_pct: tilePctOrNull(ownValue(seg, "pace_pct")),
      label: tileText(ownValue(seg, "label"), 32),
      sub: tileText(ownValue(seg, "sub"), 32),
    });
  }
  return out.length > 1 ? out : null;
}

/** Re-validate one server tile (prototype-safe, bounded, stale never green). Null when unusable. */
export function normalizeTile(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const id = String(ownValue(raw, "id") ?? "").toLowerCase();
  if (!/^[a-z0-9][a-z0-9-]{0,63}$/.test(id)) return null;
  const label = tileText(ownValue(raw, "label"), 40);
  if (!label) return null;
  const group = String(ownValue(raw, "group") ?? "");
  const stale = ownValue(raw, "stale") === true;
  const lvl = String(ownValue(raw, "level") ?? "");
  const pctRaw = ownValue(raw, "pct");
  const pctN = pctRaw === null || pctRaw === undefined || pctRaw === "" || typeof pctRaw === "boolean" ? NaN : Number(pctRaw);
  const paceRaw = ownValue(raw, "pace_pct");
  const paceN = paceRaw === null || paceRaw === undefined || paceRaw === "" || typeof paceRaw === "boolean" ? NaN : Number(paceRaw);
  const more = ownValue(raw, "more");
  const provider = String(ownValue(raw, "provider") ?? "");
  const source = String(ownValue(raw, "source") ?? "local").toLowerCase();
  const rawPoolKind = String(ownValue(raw, "pool_kind") ?? "").toLowerCase();
  const pool_kind = rawPoolKind === "agent_quota" || rawPoolKind === "spend_cap" ? rawPoolKind : "";
  return {
    id,
    group: TILE_GROUPS.some((g) => g.id === group) ? group : "other",
    source: /^[a-z0-9][a-z0-9-]{0,47}$/.test(source) ? source : "local",
    label,
    value: tileText(ownValue(raw, "value"), 32),
    unit: tileText(ownValue(raw, "unit"), 12),
    pct: Number.isFinite(pctN) ? Math.min(100, Math.max(0, pctN)) : null,
    pace_pct: Number.isFinite(paceN) ? Math.min(100, Math.max(0, paceN)) : null,
    level: stale ? "unknown" : (TILE_LEVELS.includes(lvl) ? lvl : "unknown"),
    detail: tileText(ownValue(raw, "detail"), 80),
    more: (Array.isArray(more) ? more : []).map((m) => tileText(m, 80)).filter(Boolean).slice(0, 4),
    icon: Object.prototype.hasOwnProperty.call(TILE_PROVIDER_ICONS, provider) ? TILE_PROVIDER_ICONS[provider] : "",
    stale,
    action: normalizeTileAction(ownValue(raw, "action")),
    subvalue: tileText(ownValue(raw, "subvalue"), 40),
    vital: tileText(ownValue(raw, "vital"), 12),
    segments: normalizeTileSegments(ownValue(raw, "segments")),
    pool_kind,
    remaining_fraction: typeof ownValue(raw, "remaining_fraction") === "number" ? ownValue(raw, "remaining_fraction") : null,
    limit_reached: ownValue(raw, "limit_reached") === true,
  };
}

/**
 * Machine tile groups in canonical order: [{ id, label, tiles: [...] }]. Groups without tiles are
 * dropped except "other" (it renders a calm empty state until Glass-in). `extra` tiles (client-side
 * ones like the PWA offline cache or Herdr media cache) are merged in after the server's.
 */
export function machineTileGroups(data, extra = []) {
  const raw = Array.isArray(ownValue(data, "tiles")) ? ownValue(data, "tiles") : [];
  const seen = new Set();
  const byGroup = new Map(TILE_GROUPS.map((g) => [g.id, []]));
  for (const t of [...raw.slice(0, MAX_TILES), ...(Array.isArray(extra) ? extra : [])]) {
    const tile = normalizeTile(t);
    if (!tile || seen.has(`${tile.source}:${tile.id}`)) continue;
    seen.add(`${tile.source}:${tile.id}`);
    byGroup.get(tile.group).push(tile);
  }
  return TILE_GROUPS
    .map((g) => ({ id: g.id, label: g.label, tiles: byGroup.get(g.id) }))
    .filter((g) => g.tiles.length || g.id === "other");
}

/**
 * Tile grid columns from the measured surface width (layout px), so no tile drops under ~140px:
 * phone 2; drawer 1 below 340, else 2; Mission Control 1 below 320, 2 below 840, 3 below 1200,
 * then 4. An unmeasured width (0) keeps the old defaults (drawer 2, Mission 3).
 */
export function tileGridColumns(surface, widthPx = 0) {
  const raw = Number(widthPx);
  const w = Number.isFinite(raw) && raw > 0 ? raw : 0;
  if (surface === "drawer") return w && w < 340 ? 1 : 2;
  if (surface !== "mission") return 2;
  if (!w) return 3;
  if (w < 320) return 1;
  if (w < 840) return 2;
  return w < 1200 ? 3 : 4;
}

// ---- Live vitals band, quiet infra footer, workspace-grouped Playbooks --------------------------

const VITAL_HOST_PICKS = Object.freeze([["memory", "Mem"], ["disk", "Disk"], ["swap", "Swap"], ["cpu", "Load"]]);
const INFRA_GROUP_IDS = Object.freeze(["watchers", "service", "other"]);
const INFRA_OK_NAMES = Object.freeze({ watchers: "Watchers", service: "service", other: "other boxes" });
const PLAYBOOK_ID_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/;
const PCT_VALUE_RE = /^\s*(\d+(?:\.\d+)?)\s*%\s*$/;
const QUOTA_LEVEL_RANK = Object.freeze({ unknown: 0, ok: 1, warn: 2, crit: 3 });

// HS622: a row's word ("Stalled", "Slowing") wins over its bar's percentage; Load prints its multiple ("2.9×").
const LOAD_MULTIPLE_RE = /^\d+(?:\.\d)?×$/;
function vitalPctText(t) {
  if (t.vital) return t.vital;
  if (t.pct === null || LOAD_MULTIPLE_RE.test(t.value)) return t.value;
  return `${Math.round(t.pct)}%`;
}

/** Host readings older than this (or a failed fetch) blank the Live band's host rows. Normal worst case ~65s. */
export const HOST_STALE_SEC = 120;

/** Short age for the host header: "45s old", "4m old", "2h old". */
export function hostAgeText(ageSec) {
  const s = Math.max(0, Math.floor(Number(ageSec) || 0));
  if (s < 60) return `${s}s old`;
  if (s < 3600) return `${Math.floor(s / 60)}m old`;
  return `${Math.floor(s / 3600)}h old`;
}

/**
 * Is the host reading in `data` fresh enough to show? { stale, ageSec, text }. Stale when the last fetch
 * failed, when `collected_at` is missing or unreadable, or when it is older than HOST_STALE_SEC. A clock
 * that puts `collected_at` in the future reads as age 0. `text` is "" while fresh (the age shows only when stale).
 */
export function hostReadingAge(data, nowMs = Date.now(), { failed = false } = {}) {
  const at = Date.parse(String(ownValue(data, "collected_at") ?? ""));
  const ageSec = Number.isFinite(at) && Number.isFinite(nowMs) ? Math.max(0, Math.round((nowMs - at) / 1000)) : null;
  const stale = failed === true || ageSec === null || ageSec > HOST_STALE_SEC;
  return { stale, ageSec, text: stale ? (ageSec === null ? "no reading" : hostAgeText(ageSec)) : "" };
}

/** Effective 0..100 usage for one Capacity tile. Multi-tank tiles use effective_used_pct (t.value)
 *  or the mean across their tank segments so banked reset credits aren't double-counted or inflated. */
function capacityPoolPct(t) {
  if (!t) return null;
  if (Array.isArray(t.segments) && t.segments.length >= 2) {
    const m = PCT_VALUE_RE.exec(String(t.value || ""));
    if (m) {
      const n = Number(m[1]);
      if (Number.isFinite(n)) return Math.min(100, Math.max(0, n));
    }
    const vals = t.segments.map((s) => s && s.pct).filter((n) => typeof n === "number" && Number.isFinite(n));
    if (vals.length) return vals.reduce((a, b) => a + b, 0) / vals.length;
  }
  return typeof t.pct === "number" && Number.isFinite(t.pct) ? Math.min(100, Math.max(0, t.pct)) : null;
}

function worstQuotaLevel(entries, peakPct) {
  let rank = 0;
  for (const { tile } of entries) {
    const r = Object.prototype.hasOwnProperty.call(QUOTA_LEVEL_RANK, tile.level) ? QUOTA_LEVEL_RANK[tile.level] : 0;
    if (r > rank) rank = r;
  }
  if (typeof peakPct === "number" && Number.isFinite(peakPct)) {
    if (peakPct >= 95 && rank < 3) rank = 3;
    else if (peakPct >= 80 && rank < 2) rank = 2;
  }
  return rank === 3 ? "crit" : (rank === 2 ? "warn" : (rank === 1 ? "ok" : "unknown"));
}

function rollupQuota(cap) {
  if (!cap.length) return null;
  const agentPools = cap.filter((t) => t.pool_kind !== "spend_cap");
  // Roll up coding-agent quota windows only; fall back to spend_cap tiles only when no agent pools exist.
  const target = agentPools.length ? agentPools : cap;
  const staleCount = target.filter((t) => t.stale === true).length;
  const fresh = [];
  for (const tile of target) {
    if (tile.stale === true) continue;
    const effPct = capacityPoolPct(tile);
    if (effPct !== null) {
      const exact = tile.segments ? null : quotaDisplay(tile.remaining_fraction);
      const remaining = exact ? tile.remaining_fraction : (100 - effPct) / 100;
      fresh.push({ tile, effPct, remaining });
    }
  }
  if (staleCount === target.length) {
    if (target.length === 1) {
      const q = target[0];
      return {
        id: q.id, label: q.label, value: "Stale", pct: null, pace_pct: null, level: "unknown",
        segments: null, sub: [q.label, q.detail || "stale"].filter(Boolean).join(" · "),
        poolCount: 1, freshCount: 0, staleCount: 1, peak: null,
      };
    }
    return {
      id: "quota-rollup", label: "Fleet Quota", value: "Stale", pct: null, pace_pct: null, level: "unknown",
      segments: null, sub: `${target.length} pools · all stale`,
      poolCount: target.length, freshCount: 0, staleCount, peak: null,
    };
  }
  if (!fresh.length) {
    const q = target.find((t) => t.stale !== true) || target[0];
    return {
      id: q.id, label: q.label, value: q.value || "—", pct: null, pace_pct: null, level: q.level,
      segments: null,
      sub: target.length >= 2
        ? `${target.length} pools${staleCount ? ` · ${staleCount} stale` : ""}`
        : [q.label, q.detail].filter(Boolean).join(" · "),
      poolCount: target.length, freshCount: 0, staleCount, peak: null,
    };
  }
  if (fresh.length === 1 && staleCount === 0) {
    const { tile: q, effPct, remaining } = fresh[0];
    const display = agentPools.length ? quotaDisplay(remaining, q.limit_reached) : null;
    const pct = display?.used_pct ?? Math.round(effPct);
    const left = display && (display.exhausted || remaining < 0.01) ? display.left : "";
    return {
      id: q.id, label: q.label, value: `${pct}%`,
      pct, pace_pct: q.pace_pct, level: q.level, segments: q.segments,
      sub: [q.label, left, q.detail].filter(Boolean).join(" · "),
      poolCount: target.length, freshCount: 1, staleCount: 0,
      peak: { id: q.id, label: q.label, pct },
    };
  }
  const remaining = fresh.reduce((sum, e) => sum + e.remaining, 0) / fresh.length;
  const usedPct = agentPools.length ? quotaDisplay(remaining).used_pct : Math.round(100 - remaining * 100);
  const paces = fresh
    .map((e) => e.tile.pace_pct)
    .filter((p) => typeof p === "number" && Number.isFinite(p));
  const pacePct = paces.length ? Math.round(paces.reduce((sum, p) => sum + p, 0) / paces.length) : null;
  let peak = fresh[0];
  for (let i = 1; i < fresh.length; i += 1) {
    const cur = fresh[i];
    if (cur.remaining < peak.remaining) {
      peak = cur;
    } else if (cur.remaining === peak.remaining) {
      const curRank = QUOTA_LEVEL_RANK[cur.tile.level] || 0;
      const peakRank = QUOTA_LEVEL_RANK[peak.tile.level] || 0;
      if (curRank > peakRank) peak = cur;
    }
  }
  const peakDisplay = agentPools.length ? quotaDisplay(peak.remaining, peak.tile.limit_reached) : null;
  const peakPct = peakDisplay?.used_pct ?? Math.round(peak.effPct);
  const level = worstQuotaLevel(fresh, peak.effPct);
  const staleNote = staleCount ? ` · ${staleCount} stale` : "";
  const peakLeft = peakDisplay && (peakDisplay.exhausted || peak.remaining < 0.01) ? ` · ${peakDisplay.left}` : "";
  const sub = `${fresh.length >= 2 ? `${fresh.length} pools · ` : ""}${peak.tile.label} ${peakPct}%${peakLeft}${staleNote}`;
  return {
    id: "quota-rollup", label: "Fleet Quota", value: `${usedPct}%`, pct: usedPct, pace_pct: pacePct,
    level, segments: null, sub, poolCount: target.length, freshCount: fresh.length, staleCount,
    peak: { id: peak.tile.id, label: peak.tile.label, pct: peakPct },
  };
}

/**
 * Live's 2-column vitals band from machineTileGroups(): { quota, host, capacityCount, hostCount }.
 * quota = a combined Fleet Quota rollup across all fresh Capacity pools (mean usage + mean pace,
 * worst-pool level propagation, peak-pool subline, fail-closed when all pools are stale; single
 * fresh pool falls back to that pool directly) as { id, label, value, pct, pace_pct, level,
 * segments, sub, poolCount, freshCount, staleCount, peak } or null; host = up to four slim meters
 * { id, label, value, pct, pace_pct, level, word } for Mem, Disk (root first), Swap and Load. With
 * `{ hostStale: true }` the host rows keep their labels but read "—" with no bar and the unknown tone.
 */
export function liveVitals(groups, { hostStale = false } = {}) {
  const list = Array.isArray(groups) ? groups : [];
  const tilesOf = (id) => {
    const g = list.find((x) => x && x.id === id);
    return g && Array.isArray(g.tiles) ? g.tiles : [];
  };
  const cap = tilesOf("capacity");
  const quota = rollupQuota(cap);
  const hostTiles = tilesOf("host");
  const host = [];
  for (const [key, label] of VITAL_HOST_PICKS) {
    const t = key === "disk"
      ? (hostTiles.find((x) => x.id === "disk-root") || hostTiles.find((x) => x.id.startsWith("disk-")))
      : hostTiles.find((x) => x.id === key);
    if (!t) continue;
    host.push(hostStale
      ? { id: t.id, label, value: "—", pct: null, pace_pct: null, level: "unknown", word: false }
      : { id: t.id, label, value: vitalPctText(t), pct: t.pct, pace_pct: t.pace_pct ?? null, level: t.level, word: Boolean(t.vital) });
  }
  return { quota, host, capacityCount: cap.length, hostCount: hostTiles.length };
}

/** The infra footer's stable section name: the button always says what it folds, never the alert. */
export const INFRA_SECTION_LABEL = "Watchers · Service · Boxes";

/**
 * Live's quiet infra footer (Watchers · Steer service · Other boxes):
 * { level, label, status, text, alert, alertKey, groups, loud }.
 * `label` is the stable section name. Calm `text` reads one line ("Watchers · service ok"); a warn / crit
 * tile fills `alert` ("edge-relay: 2 security updates"); calm `status` is a short "All ok" / "None reporting") and `alertKey` (its `source:id` tile key) so the
 * alert can jump to the tile it names, and opens the footer. Hollow "unknown" tiles stay calm.
 */
export function liveInfraSummary(groups) {
  const list = (Array.isArray(groups) ? groups : []).filter((g) => g && INFRA_GROUP_IDS.includes(g.id));
  const tiles = list.flatMap((g) => (Array.isArray(g.tiles) ? g.tiles : []));
  const loud = tiles.filter((t) => t && (t.level === "warn" || t.level === "crit"));
  const level = loud.some((t) => t.level === "crit") ? "crit" : (loud.length ? "warn" : "ok");
  // Worst first, so the alert (and its jump) names the crit tile before a warn.
  const ranked = [...loud].sort((a, b) => (b.level === "crit") - (a.level === "crit"));
  let text;
  let alert = "";
  let alertKey = "";
  if (ranked.length) {
    alert = ranked.slice(0, 2).map((t) => {
      const what = String(t.detail || t.value || "").trim();
      return what ? `${t.label}: ${what}` : String(t.label || "");
    }).join(" · ") + (ranked.length > 2 ? ` · +${ranked.length - 2} more` : "");
    alertKey = `${ranked[0].source || "local"}:${ranked[0].id}`;
    text = alert;
  } else {
    const names = list.filter((g) => g.tiles && g.tiles.length).map((g) => INFRA_OK_NAMES[g.id]);
    text = names.length ? `${names.join(" · ")} ok` : "No watchers reporting";
  }
  const status = ranked.length ? "" : (text === "No watchers reporting" ? "None reporting" : "All ok");
  return { level, label: INFRA_SECTION_LABEL, status, text, alert, alertKey, groups: list, loud: loud.length };
}

/** Filter pills: "scheduled" / "on-demand" pressed state → { scheduled, onDemand }; none or both = all. */
function playbookFilterShows(filter, trigger) {
  const f = filter && typeof filter === "object" ? filter : {};
  const sched = f.scheduled === true;
  const od = f.onDemand === true;
  if (sched === od) return true;
  return trigger === "on-demand" ? od : sched;
}

/** Steer presets are weekly scheduled playbooks: hidden only while On demand alone is pressed. */
export function playbookPresetsVisible(filter) {
  return playbookFilterShows(filter, "schedule");
}

/**
 * Workspace-grouped Playbooks: [{ owner, rows, onDemand, scheduled }] in teamOrder, then
 * alphabetically; with `workspaces` the System group is pinned first and tagged `isSystem`. Inside a group on-demand playbooks (e.g. Catch Up) lead, then scheduled ones in
 * server order. `filter` = { scheduled, onDemand }; none pressed (or both) shows everything, and a
 * group the filter empties is dropped. Rows keep the server object (own owner / id re-validated).
 */
export function playbookGroups(routines, { teamOrder = [], filter = null, workspaces = [] } = {}) {
  const order = (Array.isArray(teamOrder) ? teamOrder : []).map((x) => String(x || ""));
  const byOwner = new Map();
  for (const r of Array.isArray(routines) ? routines : []) {
    if (!r || typeof r !== "object" || Array.isArray(r)) continue;
    const owner = String(ownValue(r, "owner") ?? "");
    const id = String(ownValue(r, "id") ?? "");
    if (!TEAM_OWNER_RE.test(owner) || !PLAYBOOK_ID_RE.test(id)) continue;
    const trigger = routineTrigger(r);
    if (!playbookFilterShows(filter, trigger)) continue;
    if (!byOwner.has(owner)) byOwner.set(owner, []);
    byOwner.get(owner).push({ r, trigger });
  }
  const rank = (o) => {
    const i = order.indexOf(o);
    return i < 0 ? order.length : i;
  };
  const groups = [...byOwner.keys()]
    .sort((a, b) => rank(a) - rank(b) || a.localeCompare(b))
    .map((owner) => {
      const list = byOwner.get(owner);
      const onDemand = list.filter((x) => x.trigger === "on-demand").map((x) => x.r);
      const scheduled = list.filter((x) => x.trigger !== "on-demand").map((x) => x.r);
      return { owner, rows: [...onDemand, ...scheduled], onDemand: onDemand.length, scheduled: scheduled.length };
    });
  return pinSystemFirst(groups, workspaces);
}

const HOST_DOMAIN_SUFFIX_RE = /\.(?:local|lan|home|internal|localdomain|home\.arpa|ts\.net|tailscale\.net)$/i;
const HOST_GENERIC_LABELS = new Set(["host", "localhost"]);

/**
 * D211: a readable machine name. A configured label (not the generic "Host") wins; otherwise the
 * OS hostname is prettified: domain suffixes and the rest of an FQDN dropped, cloud "ip-192-0-2-10"
 * names shown as the address, an obvious random hex suffix dropped, "-" / "_" become spaces, and
 * each word gets a capital ("my-workstation.local" -> "My Workstation", "prod_box-01" -> "Prod Box 01").
 */
export function formatMachineHost(host, label) {
  const lbl = cleanSingleLine(typeof label === "string" ? label : "");
  if (lbl && !HOST_GENERIC_LABELS.has(lbl.toLowerCase())) return lbl.slice(0, 40);
  let h = cleanSingleLine(typeof host === "string" ? host : "").replace(/\s+/g, "-").replace(/[^A-Za-z0-9._-]+/g, "");
  if (!h) return "Host";
  if (/^\d{1,3}(?:\.\d{1,3}){3}$/.test(h)) return h;
  while (HOST_DOMAIN_SUFFIX_RE.test(h)) h = h.replace(HOST_DOMAIN_SUFFIX_RE, "");
  h = h.split(".")[0] || h;
  const aws = /^ip-(\d{1,3})-(\d{1,3})-(\d{1,3})-(\d{1,3})$/i.exec(h);
  if (aws) return aws.slice(1).join(".");
  const words = h.split(/[-_]+/).filter(Boolean);
  if (words.length > 1 && /^(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{6,}$/i.test(words[words.length - 1])) words.pop();
  return words.map((w) => w.charAt(0).toUpperCase() + w.slice(1)).join(" ").slice(0, 40).trim() || "Host";
}

/** Machine host strip parts: { host, uptime } where uptime is "up 12d" or "" when unavailable. */
export function machineStripParts(data) {
  const m = ownValue(data, "machine");
  const host = formatMachineHost(ownValue(m, "host"), ownValue(m, "label"));
  const rawUp = ownValue(m, "uptime_days");
  const up = typeof rawUp === "number" || (typeof rawUp === "string" && rawUp.trim() !== "") ? Number(rawUp) : NaN;
  const uptime = Number.isFinite(up) && up >= 0 ? `up ${up >= 1 ? Math.round(up) : (up % 1 ? up.toFixed(1) : up)}d` : "";
  return { host, uptime };
}

/**
 * Calm Machine host strip: "My Workstation · up 12d" (or just the name). Load is not repeated
 * here: the Host group's Load tile already says how backed up the host is.
 */
export function machineStripSummary(data) {
  const { host, uptime } = machineStripParts(data);
  return uptime ? `${host} · ${uptime}` : host;
}

/**
 * HS231 security boundary: plan a routine prefill without ever leaking another workspace's draft
 * or attachments. Allows seeding an empty composer or merging strictly within the SAME explicit
 * workspace; refuses cross-owner/unset-owner drafts and unknown target workspaces.
 */
export function planComposerPrefill({ currentText = "", currentOwner = "", hasAttachments = false, targetOwner = "", prefill = "", validOwners = null } = {}) {
  const act = normalizeTileAction({ kind: "steer", owner: targetOwner, prefill });
  if (!act) return { ok: false, reason: "invalid" };
  if (Array.isArray(validOwners)) {
    const allowed = new Set(validOwners.map((w) => String(w || "")).filter(Boolean));
    if (!allowed.has(act.owner)) return { ok: false, reason: "unknown-owner" };
  }
  const hasDraft = Boolean(String(currentText || "").trim()) || Boolean(hasAttachments);
  if (!hasDraft) return { ok: true, owner: act.owner, text: act.prefill, merged: false };
  const curOwn = typeof currentOwner === "string" ? currentOwner : "";  // exact: a draft for `Ops` is not a draft for `ops`
  if (!curOwn || curOwn !== act.owner) return { ok: false, reason: "draft-conflict" };
  return { ok: true, owner: act.owner, text: mergeComposerPrefill(currentText, act.prefill), merged: true };
}

const ROUTINE_PROVENANCE_OWNER_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
export const ROUTINE_ID_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/;

/**
 * Validate and return same-owner playbook provenance `{ owner, id }` for a card, or `null`.
 * Fail-closed: rejects cross-workspace owner mismatches and malformed slugs.
 */
export function routineRefOf(item) {
  if (!item || typeof item !== "object") return null;
  const itemOwner = String(item.owner || "");  // as the row carries it: a retired `Ops` has no routine of `ops`
  if (!ROUTINE_PROVENANCE_OWNER_RE.test(itemOwner)) return null;
  const ref = item.routine_ref && typeof item.routine_ref === "object" ? item.routine_ref : null;
  if (ref) {
    const refOwner = String(ref.owner || "");
    const refId = String(ref.id || "").trim();
    if (refOwner !== itemOwner || !ROUTINE_ID_RE.test(refId)) return null;
    return { owner: itemOwner, id: refId };
  }
  const rid = typeof item.routine_id === "string" ? item.routine_id.trim() : "";
  if (!rid || !ROUTINE_ID_RE.test(rid)) return null;
  return { owner: itemOwner, id: rid };
}

/** A fill-only chip's note ("A — ") goes ahead of anything already typed, never twice, within `max` chars. */
export function seedReplyDraft(note, existing = "", max = Infinity) {
  const seed = String(note ?? "");
  const cur = String(existing ?? "");
  const out = cur.startsWith(seed) ? cur : seed + cur;
  return Number.isFinite(max) && max >= 0 ? out.slice(0, max) : out;
}

const SAFE_URL_MAX_CHARS = 2048;

/**
 * The one http(s) link check for the PWA and Herdr Desktop (whose links reach the OS opener): the normalized
 * href, or "" for another scheme, userinfo (`user:pass@`), a raw or encoded backslash, whitespace or control
 * characters, a missing host, or a malformed / out-of-range port.
 */
export function safeHttpUrl(raw) {
  if (typeof raw !== "string") return "";
  const s = raw.trim();
  if (!s || s.length > SAFE_URL_MAX_CHARS || !/^https?:\/\//i.test(s)) return "";
  if (/[\u0000-\u001f\u007f-\u009f\u2028\u2029\s\\]|%5c/i.test(s)) return "";
  const auth = s.slice(s.indexOf("://") + 3).split(/[/?#]/, 1)[0];
  if (!auth || auth.includes("@")) return "";
  let host = auth;
  let port = null;
  if (auth.startsWith("[")) {
    const end = auth.indexOf("]");
    if (end < 2) return "";
    host = auth.slice(0, end + 1);
    const rest = auth.slice(end + 1);
    if (rest) {
      if (!rest.startsWith(":")) return "";
      port = rest.slice(1);
    }
  } else if (auth.includes(":")) {
    host = auth.slice(0, auth.indexOf(":"));
    port = auth.slice(auth.indexOf(":") + 1);
  }
  if (!host || (port !== null && (!/^[0-9]{1,5}$/.test(port) || Number(port) < 1 || Number(port) > 65535))) return "";
  if (typeof URL !== "function") return s;
  try {
    const u = new URL(s);
    if ((u.protocol !== "http:" && u.protocol !== "https:") || !u.hostname || u.username || u.password) return "";
    return u.href;
  } catch {
    return "";
  }
}

const SOCIAL_LINK_HOSTS = Object.freeze([
  ["instagram", Object.freeze(["instagram.com", "instagr.am"])],
  ["facebook", Object.freeze(["facebook.com", "fb.com", "fb.watch"])],
]);

/**
 * "instagram" or "facebook" when a link's own host is one of theirs or a subdomain of it, else "". Only the host
 * counts: `evilinstagram.com`, `instagram.com.example.org` and `example.org/?u=facebook.com` are plain links.
 */
export function socialLinkSite(url) {
  const m = /^https?:\/\/([^/?#:]+)/i.exec(safeHttpUrl(url));
  if (!m) return "";
  const host = m[1].toLowerCase();
  const site = SOCIAL_LINK_HOSTS.find(([, hosts]) => hosts.some((h) => host === h || host.endsWith(`.${h}`)));
  return site ? site[0] : "";
}

// ---- Pasted links (composer link chips) ------------------------------------------------------------
// Client-side screening only for a calm toast; the server's preflight stays the boundary.

export const MAX_ATTACHED_LINKS = 10;
const LINK_BAD_CHAR_RE = /[\s\u0000-\u001f\u007f-\u009f\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb]/;
// Mirrors desk_d.LINK_AUTHORITY_RE: DNS labels (IDN ok), an IPv6 literal, optional port, nothing else.
const LINK_AUTHORITY_RE = /^(?:\[[0-9A-Fa-f:.]+\]|(?:[A-Za-z0-9._~-]|[^\x00-\x7f])+)(?::[0-9]{1,5})?$/;
// Mirrors steer_validate.screen_link_url: a capability path, provider secret or token parameter is a secret.
const LINK_SECRET_PREFIX_RE = /(?:^|[^A-Za-z0-9])(?:(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{8,}|whsec_[A-Za-z0-9]{8,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|glpat-[A-Za-z0-9_-]{16,}|lin_(?:api|oauth)_[A-Za-z0-9]{16,}|xox[abposr]-[A-Za-z0-9-]{8,}|xapp-[A-Za-z0-9-]{8,}|AIza[0-9A-Za-z_-]{20,}|sk-(?:ant-|proj-)?[A-Za-z0-9_-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})/;
const LINK_CREDENTIAL_PARAMS = new Set(["token", "access_token", "refresh_token", "id_token", "auth_token", "api_key", "apikey", "api-key", "key",
  "secret", "client_secret", "password", "passwd", "pwd", "pass", "auth", "authorization", "bearer", "sig", "signature",
  "x-amz-signature", "x-amz-security-token", "x-amz-credential", "x-goog-signature", "x-goog-credential", "session", "session_id",
  "sessionid", "sid", "jwt", "cookie", "private_key", "pat", "webhook_secret", "signing_secret", "otp", "magic", "magic_link",
  "invite_token", "reset_token"]);
const LINK_CREDENTIAL_SUFFIXES = ["_token", "-token", "_secret", "-secret", "_password", "_signature", "_apikey", "_api_key"];

function fullyUnquote(v) {
  let out = String(v || "");
  for (let i = 0; i < 3; i++) {
    let nxt;
    try {
      nxt = decodeURIComponent(out);
    } catch {
      break;
    }
    if (nxt === out) break;
    out = nxt;
  }
  return out;
}

function rawLinkAuthority(raw) {
  const m = /^https?:\/\/([^/?#]*)/i.exec(String(raw || ""));
  return m ? m[1] : null;
}

/** Browsers turn "\" into "/" in http(s) URLs (host\v\x opens path /v/x), so any backslash is refused. */
export function linkHasBackslash(raw) {
  const s = String(raw || "");
  return s.includes("\\") || fullyUnquote(s).includes("\\");
}

/** The paste as one http(s) link (the whole trimmed text), or null. */
export function parsePastedLink(text) {
  const raw = String(text == null ? "" : text).trim();
  if (!raw || raw.length > SAFE_URL_MAX_CHARS || LINK_BAD_CHAR_RE.test(raw) || linkHasBackslash(raw)) return null;
  const authority = rawLinkAuthority(raw);
  if (authority === null || !LINK_AUTHORITY_RE.test(authority)) return null;
  let u;
  try {
    u = new URL(raw);
  } catch {
    return null;
  }
  if ((u.protocol !== "https:" && u.protocol !== "http:") || !u.hostname) return null;
  if (u.username || u.password || /^[a-z]+:\/\/[^/?#]*@/i.test(raw)) return null;
  return raw;
}

/** Why a link would be held as a secret ("credential_parameter", "secret_prefix", ...), or null. */
export function linkSecretReason(url) {
  if (linkHasBackslash(url)) return "backslash_url";
  const authority = rawLinkAuthority(url);
  if (authority !== null && !authority.includes("@") && !LINK_AUTHORITY_RE.test(authority)) return "ambiguous_authority";
  let u;
  try {
    u = new URL(String(url || ""));
  } catch {
    return "malformed_url";
  }
  if (u.username || u.password) return "url_userinfo";
  const path = fullyUnquote(u.pathname);
  const query = u.search.replace(/^\?/, "");
  const fragment = u.hash.replace(/^#/, "");
  const segs = path.split("/").filter(Boolean);
  for (let i = 0; i < segs.length - 1; i++) {
    if (segs[i].toLowerCase() === "v" && segs[i + 1].trim()) return "capability_path";
  }
  if ([path, fullyUnquote(query), fullyUnquote(fragment)].some((b) => LINK_SECRET_PREFIX_RE.test(b))) return "secret_prefix";
  const sources = [query];
  if (fragment.includes("=")) sources.push(fragment, fragment.includes("?") ? fragment.split("?").slice(1).join("?") : "");
  for (const src of sources) {
    if (!src) continue;
    for (const [rawName, rawValue] of new URLSearchParams(src)) {
      const name = fullyUnquote(rawName).trim().toLowerCase();
      const value = fullyUnquote(rawValue).trim();
      if (!value) continue;
      if (LINK_CREDENTIAL_PARAMS.has(name) || LINK_CREDENTIAL_SUFFIXES.some((sfx) => name.endsWith(sfx))) return "credential_parameter";
      if (name === "code" && value.length >= 16) return "credential_parameter";
    }
  }
  return null;
}

// ---- Card view-models (renderers own markup and colour) -------------------------------------------

export function isAlertItem(item) {
  return Boolean(item && item.alert_meta && typeof item.alert_meta === "object" && !Array.isArray(item.alert_meta));
}

/** Options in key order: numbers numerically, letters naturally. */
export function sortOptions(rawOpts) {
  const list = Array.isArray(rawOpts) ? [...rawOpts] : [];
  return list.sort((a, b) => {
    const ka = String(a?.key || "");
    const kb = String(b?.key || "");
    const na = Number(ka);
    const nb = Number(kb);
    if (!Number.isNaN(na) && !Number.isNaN(nb)) return na - nb;
    return ka.localeCompare(kb, undefined, { numeric: true, sensitivity: "base" });
  });
}

/** { key, isRec, cleanLabel, detail, raw }: a "Recommended:" / "(rec)" marker becomes isRec. */
export function parseOptionDisplay(opt) {
  const raw = String(opt?.label || "").trim();
  const isRec = Boolean(opt?.recommended) || /\brec\b|\brecommended\b/i.test(raw);
  const cleanLabel = raw
    .replace(/^(?:recommended|rec)\s*[:\-—–]\s*/i, "")
    .replace(/\s*\((?:recommended|rec)\)\s*$/i, "")
    .trim() || raw;
  const detail = String(opt?.detail || "").trim();
  return { key: String(opt?.key || ""), isRec, cleanLabel, detail, raw };
}

/** Alert severity: { key: urgent | watch | resolved, label }. */
export function alertSeverityInfo(meta) {
  const raw = String(meta?.severity || "watch").toLowerCase();
  if (raw === "urgent") return { key: "urgent", label: "Urgent" };
  if (raw === "resolved") return { key: "resolved", label: "Resolved" };
  return { key: "watch", label: "Watch" };
}

/**
 * Alert metric parts: events, users, issues, then first / last seen. `seen(iso, isFirst)` words the times for
 * its renderer and returns "" to drop one.
 */
export function alertMetricsParts(meta, includeFirstSeen = false, seen = () => "") {
  const parts = [];
  const n = (k) => (typeof meta?.[k] === "number" && Number.isFinite(meta[k]) ? meta[k] : null);
  if (n("events") !== null) parts.push(`${meta.events} ${meta.events === 1 ? "event" : "events"}`);
  if (n("users") !== null) parts.push(`${meta.users} ${meta.users === 1 ? "user" : "users"}`);
  if (n("issue_count") !== null && meta.issue_count > 1) parts.push(`${meta.issue_count} issues`);
  for (const [key, first] of [["first_seen", true], ["last_seen", false]]) {
    if ((first && !includeFirstSeen) || !meta?.[key]) continue;
    const text = seen(meta[key], first);
    if (text) parts.push(text);
  }
  return parts;
}

/**
 * Activity counts from { waiting, parkedActions, snoozed, recentStats, activity }. `history` = threads in the selected
 * History range, the sum of its workspace numbers (historyTabCount).
 */
// ---- Working rows: waits with a due time (`steer ack <CODE> "..." --until <time>`) --------------------

/** Elapsed time for a Working row: <1m · 7m · 2h 5m · 3d. */
export function waitDurLabel(iso, nowMs = Date.now()) {
  const ts = Date.parse(String(iso || ""));
  if (!Number.isFinite(ts)) return "";
  const mins = Math.floor(Math.max(0, nowMs - ts) / 60000);
  if (mins < 1) return "<1m";
  if (mins < 60) return `${mins}m`;
  const hrs = Math.floor(mins / 60), rem = mins % 60;
  return hrs < 24 ? (rem ? `${hrs}h ${rem}m` : `${hrs}h`) : `${Math.floor(hrs / 24)}d`;
}

/** A Working row's title and "you said" preview: a dump's context ref or words, else the decision reply. */
export function workingRowText(w, sentinel = "") {
  const isDump = w?.kind === "dump", subj = String(w?.subject || "").trim();
  const ref = isDump && w.context_ref ? contextRefLabel(w.context_ref) : "";
  return {
    title: isDump && (!subj || subj === sentinel) ? "Thought dump" : (subj || String(w?.code || "")),
    preview: ref ? `↳ ${ref}` : isDump ? String(w.summary || "").replace(/\s+/g, " ").trim().slice(0, 110)
      : String(w?.reply_text || "").replace(/^steer:\s*/i, ""),
  };
}

/** The agent's newest word on a Working row: its ack, or a later notice, which closes nothing (`notice: true`). */
export function workingUpdate(w) {
  const ack = w?.waiting_ack, n = w?.latest_notice;
  const status = typeof ack?.status === "string" ? ack.status.trim() : "";
  const nAt = Date.parse(String(n?.at || "")), subj = String(n?.subject || "").trim();
  if (subj && Number.isFinite(nAt) && !(status && Date.parse(String(ack.at || "")) >= nAt)) return { status: subj, at: n.at, notice: true };
  return { status, at: status ? String(ack.at || "") : "", notice: false };
}

/** "waiting" before the latest ack's --until, "late" from it on, "" for a row with no due time. */
export function workingDueState(w, nowMs = Date.now()) {
  const ts = Date.parse(String(w?.waiting_until || ""));
  return Number.isFinite(ts) ? (ts > nowMs ? "waiting" : "late") : "";
}

/** Working's rows: `active` (owner groups, late rows included) and `waiting` (due later), soonest due first.
 * A row whose agent is working right now (`active_working_since`) stays with its workspace whatever its --until:
 * the due time shows quietly on that row, and only a paused wait goes to the Waiting card. While the agent probes
 * behind the rows are not fresh (`fresh: false`: /api/state's waiting_meta, or a stored copy), a row no probe has
 * answered for (no agent_state) stays in flight: unknown is never shown as paused. */
export function splitWorkingRows(waiting, nowMs = Date.now(), { fresh = true } = {}) {
  const active = [], waits = [];
  for (const w of Array.isArray(waiting) ? waiting : []) {
    if (!w) continue;
    const paused = !w.active_working_since && workingDueState(w, nowMs) === "waiting" && (fresh || Boolean(w.agent_state));
    (paused ? waits : active).push(w);
  }
  waits.sort((a, b) => Date.parse(a.waiting_until) - Date.parse(b.waiting_until));
  return { active, waiting: waits };
}

/** Local due time for a wait: "until 17:00" today, "until tomorrow 09:00", "until Mon 09:00", "until 14 Dec". */
export function waitUntilLabel(iso, nowMs = Date.now()) {
  const ts = Date.parse(String(iso || ""));
  if (!Number.isFinite(ts)) return "";
  const at = new Date(ts), now = new Date(nowMs);
  const hm = `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
  const days = Math.round((new Date(at).setHours(0, 0, 0, 0) - new Date(now).setHours(0, 0, 0, 0)) / 86400000);
  if (days <= 0) return `until ${hm}`;
  if (days === 1) return `until tomorrow ${hm}`;
  if (days < 7) return `until ${["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][at.getDay()]} ${hm}`;
  return `until ${at.getDate()} ${["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][at.getMonth()]}`;
}

/** The Working pill: "3 working · 2 paused", "3 working", "2 paused". A paused wait (`steer ack --until`) is
 * owed, not in motion; "waiting" is kept for "waiting on you" alone, so it never means two things on one screen.
 * While the agent probes are syncing (`c.syncing`) the rows not known to be paused read "N in flight": a count,
 * never a confident "working". */
export function workingPillLabel(c) {
  const n = (k) => (Number.isFinite(Number(c?.[k])) && Number(c[k]) > 0 ? Math.floor(Number(c[k])) : 0);
  const paused = Math.min(n("waiting"), n("working")), active = n("working") - paused;
  const word = c?.syncing ? "in flight" : "working";
  return [active ? `${active} ${word}` : "", paused ? `${paused} paused` : ""].filter(Boolean).join(" · ");
}

export function activityCounts(v) {
  const waiting = Array.isArray(v?.waiting) ? v.waiting : [];
  const parked = Array.isArray(v?.parkedActions) ? v.parkedActions.length : 0;
  const snoozed = Array.isArray(v?.snoozed) ? v.snoozed.length : 0;
  const fresh = v?.waitingFresh !== false;
  const waits = splitWorkingRows(waiting, Number.isFinite(v?.now) ? v.now : Date.now(), { fresh }).waiting.length;
  return {
    working: waiting.length,
    syncing: !fresh && waiting.length > 0,
    waiting: waits,
    active: waiting.length - waits,
    live: waiting.filter((w) => w && w.active_working_since).length,
    acked: waiting.filter((w) => w && w.waiting_ack && typeof w.waiting_ack.status === "string" && w.waiting_ack.status.trim()).length,
    parked,
    snoozed,
    later: parked + snoozed,
    history: historyTabCount(v?.activity, v?.recentStats),
  };
}

// ---- Playbook (routine) view-models: one wording for both renderers --------------------------------

// Plain-English kinds: a watch is a free script, a routine with a preflight is a script then an agent.
export const ROUTINE_KIND_LABELS = Object.freeze({ cli_skill: "Script + agent", skill: "Agent", watch: "Script" });
export const CATCHUP_PLAYBOOK_ID = "catch-up";
export const CATCHUP_TRIGGER_LABEL = "Catch me up button";
const ROUTINE_DOW = Object.freeze(["Sundays", "Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays"]);
const PRESET_SLOT_ID_RE = /^[a-z0-9_]{1,32}$/;

export function routineKind(r) {
  const k = String(r?.kind || "");
  if (Object.prototype.hasOwnProperty.call(ROUTINE_KIND_LABELS, k)) return k;
  if (r?.mode === "watch") return "watch";
  return r?.has_preflight ? "cli_skill" : "skill";
}

/** `midnight-architect` -> `Midnight Architect` (same rule as system_tiles.routine_label). */
export function routineTitle(id) {
  const words = String(id || "").split(/[-_\s]+/).filter(Boolean);
  return words.map((w) => w.charAt(0).toUpperCase() + w.slice(1)).join(" ") || "Routine";
}

/** ok · running · care · off · expired */
export function routineState(r) {
  const status = String(r?.status || "");
  if (status === "expired") return "expired";
  if (!r || r.enabled !== true) return "off";
  if (status === "running") return "running";
  if (ROUTINE_CARE_STATUSES.includes(status)) return "care";
  return "ok";
}

export function isOnDemandRoutine(r) {
  return routineTrigger(r) === "on-demand";
}

/** "<1m", "45m", "5h 25m", "12h", "2d 3h", "12d". */
export function routineDuration(secs) {
  const s = Math.max(0, Math.floor(Number(secs) || 0));
  if (s < 60) return "<1m";
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) {
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    return m && h < 10 ? `${h}h ${m}m` : `${h}h`;
  }
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  return h && d < 10 ? `${d}d ${h}h` : `${d}d`;
}

/** Epoch ms for an ISO timestamp, or null. */
export function routineTs(iso) {
  const t = Date.parse(String(iso || ""));
  return Number.isFinite(t) ? t : null;
}

/** America/Los_Angeles -> PT, UTC stays, offsets drop; "" where the runtime has no Intl zones. */
export function routineTzShort(tz, nowMs = Date.now()) {
  if (!tz || typeof Intl === "undefined" || typeof Intl.DateTimeFormat !== "function") return "";
  try {
    const parts = new Intl.DateTimeFormat("en-US", { timeZone: String(tz), timeZoneName: "short" }).formatToParts(new Date(nowMs));
    const abbr = (parts.find((p) => p.type === "timeZoneName") || {}).value || "";
    const us = /^(America|US)\//.test(tz) ? abbr.match(/^([A-Z]{1,2})[SD]T$/) : null;
    if (us) return `${us[1]}T`;
    return /^[A-Z]{2,5}$/.test(abbr) ? abbr : "";
  } catch {
    return "";
  }
}

function routineClock(hour, minute) {
  return `${hour % 12 || 12}:${String(minute).padStart(2, "0")} ${hour < 12 ? "AM" : "PM"}`;
}

/** Common cron shapes in plain words ("Daily · 3:00 AM PT"); anything else reads "Custom schedule". */
export function routineScheduleHuman(schedule, tz, nowMs = Date.now()) {
  const f = String(schedule || "").trim().split(/\s+/);
  if (f.length !== 5) return schedule ? "Custom schedule" : "On demand";
  const [mi, hr, dom, mon, dow] = f;
  const zone = routineTzShort(tz, nowMs);
  const at = (h, m) => `${routineClock(h, m)}${zone ? ` ${zone}` : ""}`;
  const num = (v, max) => (/^\d{1,2}$/.test(v) && Number(v) <= max ? Number(v) : null);
  const m = num(mi, 59);
  const h = num(hr, 23);
  const every = (v) => {
    const x = v.match(/^\*\/(\d{1,2})$/);
    return x ? Number(x[1]) : null;
  };
  if (dom === "*" && mon === "*") {
    if (m !== null && h !== null) {
      if (dow === "*") return `Daily · ${at(h, m)}`;
      if (dow === "1-5") return `Weekdays ${at(h, m)}`;
      const d = num(dow, 7);
      if (d !== null) return `${ROUTINE_DOW[d % 7]} ${at(h, m)}`;
    }
    if (dow === "*") {
      const em = every(mi);
      if (em && hr === "*") return `Every ${em} min`;
      const eh = every(hr);
      if (m !== null && eh) return `Every ${eh}h`;
      if (m !== null && hr === "*") return `Hourly at :${String(m).padStart(2, "0")}`;
    }
  }
  return "Custom schedule";
}

/** What starts an on-demand playbook: its server label, else the Catch me up button. */
export function routineTriggerLabel(r) {
  const raw = typeof r?.trigger_label === "string" ? r.trigger_label.trim().slice(0, 64) : "";
  return raw || CATCHUP_TRIGGER_LABEL;
}

/** Row line: "Daily · 3:00 AM PT · in 5h 25m", "Catch me up button", "Off", "Expired · 2026-01-01". */
export function routineWhenLine(r, nowMs = Date.now()) {
  const state = routineState(r);
  if (state === "expired") return r.expires ? `Expired · ${r.expires}` : "Expired";
  if (state === "off") return "Off";
  if (isOnDemandRoutine(r)) return state === "running" ? `${routineTriggerLabel(r)} · running now` : routineTriggerLabel(r);
  const sched = routineScheduleHuman(r.schedule, r.timezone, nowMs);
  if (state === "running") return `${sched} · running now`;
  const next = routineTs(r.next_run_at);
  return next !== null && next > nowMs ? `${sched} · in ${routineDuration((next - nowMs) / 1000)}` : sched;
}

/** Last-run outcome: "✓ done", "⚠ timeout", "ran 2h ago", "not run yet". */
export function routineLastLabel(r, nowMs = Date.now()) {
  const status = String(r?.status || "");
  const state = routineState(r);
  if (state === "expired") return "expired";
  if (state === "running") return "● running";
  if (state === "care") return `⚠ ${status}`;
  if (["done", "ok", "success", "sent"].includes(status)) return "✓ done";
  if (["quiet", "unchanged", "no-change"].includes(status)) return "✓ quiet";
  const last = routineTs(r?.last_run_at);
  if (last !== null && last <= nowMs) return `ran ${routineDuration((nowMs - last) / 1000)} ago`;
  return state === "off" ? "" : "not run yet";
}

// ---- Playbooks list: one line per team, one short line per playbook --------------------------------

const _short = (secs) => routineDuration(secs).split(" ")[0];

/**
 * A list row's second line, in plain words: { when, last }. `when` says what starts it ("Daily · 6:00 AM PT ·
 * in 11h", "Runs when you ask", "Off"); `last` how it last went ("ran 12h ago", "Timed out", "Running now").
 * The exact runner status and full times stay in the Inspector.
 */
export function playbookRowLine(r, nowMs = Date.now()) {
  const state = routineState(r);
  if (state === "off") return { when: "Off", last: "" };
  if (state === "expired") return { when: r?.expires ? `Ended ${r.expires}` : "Ended", last: "" };
  const next = routineTs(r.next_run_at);
  const soon = state !== "running" && next !== null && next > nowMs ? ` · in ${_short((next - nowMs) / 1000)}` : "";
  const when = isOnDemandRoutine(r) ? "Runs when you ask" : `${routineScheduleHuman(r.schedule, r.timezone, nowMs)}${soon}`;
  if (state === "running") return { when, last: "Running now" };
  if (state === "care") return { when, last: { timeout: "Timed out", error: "Failed" }[String(r.status)] || "Needs a look" };
  const ran = routineTs(r.last_run_at);
  return { when, last: ran !== null && ran <= nowMs ? `ran ${_short((nowMs - ran) / 1000)} ago` : "not run yet" };
}

/** A built-in playbook's one line: when it runs; a read-only one has no switch, so it shows its live status too. */
export function presetRowLine(p, nowMs = Date.now()) {
  return [presetWhenLine(p, nowMs), p?.read_only ? String(p.status_line || "") : ""].filter(Boolean).join(" · ");
}

/** A folded built-in card's one line: { line, level }, e.g. "3 on · 8 off · optional extras from Steer". */
export function presetGroupLine(presets) {
  const list = Array.isArray(presets) ? presets : [];
  const on = list.filter((p) => p.enabled === true).length;
  const care = list.filter((p) => routineState(p) === "care").length;
  const line = [care ? `${care} need${care === 1 ? "s" : ""} a look` : "", `${on} on`, on < list.length ? `${list.length - on} off` : "",
    "optional extras from Steer"].filter(Boolean).join(" · ");
  return { line, level: care ? "warn" : (on ? "ok" : "unknown") };
}

/**
 * A team's one line over its playbooks: { line, level }, e.g. "7 playbooks · 1 needs a look · next in 3m".
 * level: warn (one needs a look) · ok · unknown (every one is off).
 */
export function playbookGroupLine(rows, nowMs = Date.now()) {
  const list = Array.isArray(rows) ? rows : [];
  const count = (...states) => list.filter((r) => states.includes(routineState(r))).length;
  const care = count("care");
  const off = count("off", "expired");
  const running = count("running");
  const live = list.filter((r) => ["ok", "care"].includes(routineState(r)));
  const next = Math.min(...live.filter((r) => !isOnDemandRoutine(r)).map((r) => routineTs(r.next_run_at)).filter((t) => t !== null && t > nowMs));
  const allOff = list.length > 0 && off === list.length;
  const line = [
    `${list.length} playbook${list.length === 1 ? "" : "s"}`,
    care ? `${care} need${care === 1 ? "s" : ""} a look` : "",
    running ? `${running} running` : "",
    allOff ? "all off" : (off ? `${off} off` : ""),
    Number.isFinite(next) ? `next in ${_short((next - nowMs) / 1000)}` : (live.length && live.every(isOnDemandRoutine) ? "when you ask" : ""),
  ].filter(Boolean).join(" · ");
  return { line, level: care ? "warn" : (allOff ? "unknown" : "ok") };
}

/** The list's plain summary: "17 run on a schedule · 5 run when you ask · 1 is off" ("" when there are none). */
export function playbookCountsLine(routines) {
  const rows = playbookGroups(routines).flatMap((g) => g.rows);
  const on = rows.filter((r) => !["off", "expired"].includes(routineState(r)));
  const ask = on.filter(isOnDemandRoutine).length;
  const timed = on.length - ask;
  const off = rows.length - on.length;
  return [
    timed ? `${timed} run${timed === 1 ? "s" : ""} on a schedule` : "",
    ask ? `${ask} run${ask === 1 ? "s" : ""} when you ask` : "",
    off ? `${off} ${off === 1 ? "is" : "are"} off` : "",
  ].filter(Boolean).join(" · ");
}

/** The rows a team shows: all of them open, and only what needs a look while folded. */
export function playbookRowsShown(rows, open) {
  return (Array.isArray(rows) ? rows : []).filter((r) => open || routineState(r) === "care");
}

/** One filter pressed is a search: teams start open and a tap folds them. Otherwise they start folded. */
export function playbookFold(openKeys, owner, filter) {
  const searching = Boolean(filter && filter.scheduled) !== Boolean(filter && filter.onDemand);
  const key = `${searching ? "pb-fold" : "pb"}:${owner}`;
  return { key, open: openKeys.has(key) !== searching };
}

/** The server's allowlisted Steer preset slots ({ id, cron, label }), in its order. */
export function presetSlots(data) {
  const raw = data && Array.isArray(data.routine_preset_slots) ? data.routine_preset_slots : [];
  return raw.filter((s) => s && typeof s.id === "string" && PRESET_SLOT_ID_RE.test(s.id) && s.cron && s.label);
}

/** "Weekly · Sun 6:00 PM PT", "Off · would run Mon 8:00 AM PT", "Every minute · workstation", "Managed outside Steer". */
export function presetWhenLine(p, nowMs = Date.now()) {
  if (p?.kind === "watch" && p.read_only) return "Managed outside Steer";
  if (p?.kind === "watch") return `${p.enabled ? p.cadence : "Off"}${p.profile ? ` · ${p.profile}` : ""}`;
  const zone = routineTzShort(p?.timezone, nowMs);
  const at = `${p?.slot_label || "—"}${zone ? ` ${zone}` : ""}`;
  return p?.enabled === true ? `${p.cadence || "Weekly"} · ${at}` : `Off · would run ${at}`;
}

/**
 * Pipeline steps [{ k, v, code? }]: trigger or schedule -> preflight -> SKILL.md -> Steer card (watches:
 * schedule -> Script -> event). `ownerLabel` names the workspace the card lands in.
 */
export function routinePipelineSteps(r, nowMs = Date.now(), ownerLabel = "") {
  const kind = routineKind(r);
  const when = isOnDemandRoutine(r) && !r.preset
    ? { k: "Trigger", v: routineTriggerLabel(r) }
    : { k: "Schedule", v: r.preset ? presetWhenLine(r, nowMs) : routineScheduleHuman(r.schedule, r.timezone, nowMs) };
  if (kind === "watch") {
    return [when, { k: "Script", v: r.script_name || "watch script", code: true }, { k: "Event", v: r.id === "host-pressure" && r.preset ? "Sustained pressure · ask an agent · 30 min cooldown" : (r.on_change ? "on change" : "every run") }];
  }
  const skill = { k: "SKILL.md", v: r.skill || "skill", code: true };
  const card = { k: "Steer card", v: r.preset ? "1 at most" : (ownerLabel || String(r.owner || "")) };
  return kind === "cli_skill"
    ? [when, { k: "CLI preflight", v: r.preflight || r.script_name || "script", code: true }, skill, card]
    : [when, skill, card];
}

/**
 * Quick-steer chips [{ id, label, text, catchup? }]. On demand: Run now (Enable while off) · Edit instructions ·
 * Add a source; a local Catch Up's Run now (`catchup: true`) asks the workspace for its catch-up. Scheduled: Run now ·
 * Change time · Pause / Enable · Edit instructions. Every other chip only prefills the composer, and a peer
 * snapshot row (`source: "snapshot"`) is read-only here: all of its chips only prefill, never a catch-up POST.
 */
export function routineChips(r) {
  const off = routineState(r) === "off";
  const edit = { id: "edit", label: "Edit instructions", text: routineKind(r) === "watch" ? "Change what the watch checks: " : "Edit the SKILL.md instructions: " };
  const run = { id: "run", label: "Run now", text: "Run it once now and tell me what it found." };
  if (isOnDemandRoutine(r)) {
    const first = off ? { id: "enable", label: "Enable", text: "Re-enable it." }
      : (r.id === CATCHUP_PLAYBOOK_ID && r.source !== "snapshot" ? { id: "run", label: "Run now", text: "", catchup: true } : run);
    return [first, edit, { id: "source", label: "Add a source", text: "Also check this source: " }];
  }
  return [
    run,
    { id: "time", label: "Change time", text: "Change the schedule to " },
    off ? { id: "enable", label: "Enable", text: "Re-enable it on its current schedule." } : { id: "pause", label: "Pause", text: "Pause it until I say otherwise." },
    edit,
  ];
}

/** Validated display/navigation data only. The strip never performs an update. */
export function releaseStripModel(raw) {
  if (!raw || typeof raw.tag !== "string" || raw.tag.length > 48
      || !/^v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:\+[A-Za-z0-9.-]+)?$/.test(raw.tag)
      || typeof raw.code !== "string" || !/^[A-Z]{1,3}[1-9][0-9]{0,4}$/.test(raw.code)) return null;
  return { tag: raw.tag, code: raw.code, label: `Steer ${raw.tag} available` };
}
