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
