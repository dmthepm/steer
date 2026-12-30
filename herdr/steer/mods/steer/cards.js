// Pure GPUI renderers for Steer's 4 core primitives (Decision, Action, FYI, Alert),
// strict 2-tier progressive disclosure (compact feed + full Detail with numbered Action steps),
// collapsible shelves (My Actions, Waiting, Snoozed), and Setup form.

import { div } from "gpui-kit";
import { h_flex, v_flex, Input } from "gpui-base";
import { run } from "herdr";
import { renderAttachmentBar, withDropTarget } from "./attachments.js";
import { renderMediaGallery } from "./media.js";
import { handoffButtonLabel, isCompactMissionWidth, isValidHandoffCode, resolveHandoffTarget } from "./mission.js";
import {
  buildActionFeedCue,
  buildFeedSummary,
  cleanContextRef,
  formatReplyReceipt,
  groupWaitingByOwner,
  isCardCode,
  isStaleDecision,
  normalizeActionMeta,
  parseContextBlocks,
  parseRiskStrip,
  providerMark,
  quickSteerChips,
  routineRefOf,
  alertMetricsParts as coreAlertMetricsParts,
  alertSeverityInfo as coreAlertSeverityInfo,
  isAlertItem,
  parseOptionDisplay,
  sortOptions,
  storedCardCode,
  stripWirePrefix,
  systemOwnerId,
  threadTimeline,
  threadTurnMeta,
} from "./steer_core.js";
import {
  actionButton,
  extractCopyBlocks,
  findAgentTarget,
  formatWakeTime,
  iconEl,
  intentIconEl,
  jumpToAgentTarget,
  linkMarkEl,
  mixHex,
  openExternalUrl,
  pill,
  replyCallout,
  sevBadge,
  squareDot,
  providerMarkEl,
  relativeTime,
  safeHttpUrl,
  semanticColors,
  styledInputField,
  tint,
  typeScale,
  ownerBadge,
  workspaceLabel,
} from "./ui.js";

/** Widest Detail content measure (px): prose and A/B/C options never stretch across a wide pane. */
export const DETAIL_MEASURE_PX = 760;

/**
 * Horizontal inset that centres Detail content in at most DETAIL_MEASURE_PX of a `containerW`
 * pane (minus its 3px kind rail). Padding, not max_w, so the scrollbar and wheel area stay at the
 * pane edge. Unknown width -> the plain `pad`.
 */
export function detailInsetPx(containerW, pad = 16, railPx = 0) {
  const w = Number(containerW);
  if (!Number.isFinite(w) || w <= 0) return pad;
  return Math.max(pad, Math.ceil((w - railPx - DETAIL_MEASURE_PX) / 2));
}

export const SNOOZE_PRESETS = [
  { id: "1h", label: "1h" },
  { id: "3h", label: "3h" },
  { id: "tonight", label: "Tonight" },
  { id: "tomorrow", label: "Tomorrow" },
  { id: "2d", label: "2d" },
  { id: "next_week", label: "Next week" },
];

export function isDecisionItem(item) {
  return Boolean(item) && !isAlertItem(item) && item.kind !== "action" && item.kind !== "notice" && item.kind !== "dump";
}

/**
 * Desktop handoff: open a shell on the right running `steer show <CODE> --remote`.
 * The code is validated; nothing secret ever goes into argv.
 */
export function openActionShell(code) {
  const clean = String(code || "").trim().toUpperCase();
  if (!isCardCode(clean)) return false;
  run("terminal.open", { place: "right", argv: ["steer", "show", clean, "--remote"] });
  return true;
}

function renderQuickSteerChips(v, t, item) {
  if (!isDecisionItem(item)) return null;
  return h_flex()
    .flex_wrap()
    .gap(4)
    .children(
      quickSteerChips(item).map((chip) =>
        h_flex()
          .id(`quick-steer-${item.code}-${chip.id}`)
          .px(11)
          .py(6)
          .rounded(999)
          .bg(t.raised)
          .border_1()
          .border_color(t.border)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover || t.selected || t.raised))
          .gap(4)
          .items_center()
          .on_click((_e, cx) => {
            if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
            v.applyQuickSteer(item, chip, cx);
          })
          .children([intentIconEl(chip.intent, semanticColors(t).body)].filter(Boolean))
          .child(div().text_size(typeScale().sub).font_semibold().text_color(t.foreground).child(chip.label)),
      ),
    );
}

/** The core severity plus this renderer's caps label and theme colours. */
export function alertSeverityInfo(meta, sc) {
  const sev = coreAlertSeverityInfo(meta);
  const color = { urgent: sc.alertUrgent, resolved: sc.alertResolved, watch: sc.alertWatch }[sev.key];
  const ink = { urgent: sc.urgentInk, resolved: sc.resolvedInk, watch: sc.watchInk }[sev.key] || color;
  return { key: sev.key, label: sev.label.toUpperCase(), color, ink };
}

export function alertMetricsParts(meta, includeFirstSeen = false) {
  return coreAlertMetricsParts(meta, includeFirstSeen, (iso, first) => `${first ? "First" : "Last"} ${relativeTime(iso)}`);
}

export function actionStepsCountLabel(item) {
  const am = normalizeActionMeta(item?.action_meta);
  const count = Number.isInteger(item?.step_count) ? item.step_count : am.steps.length;
  if (!count) return "";
  return `${count} ${count === 1 ? "step" : "steps"}`;
}

function renderJumpChip(t, idPrefix, item, workspaces) {
  const target = findAgentTarget(item, null, null, workspaces);
  if (!target) return null;
  return h_flex()
    .id(`${idPrefix}-jump-${item.code}`)
    .px(8)
    .py(2)
    .gap(4)
    .items_center()
    .rounded(999)
    .bg(t.raised)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover || t.selected || t.raised))
    .on_click((_e, cx) => {
      if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
      jumpToAgentTarget(target);
    })
    .child(div().text_size(typeScale().pill).font_semibold().text_color(t.muted).truncate().child(target.label))
    .child(iconEl("external-link", 10, t.muted));
}

function prettyLinkLabel(lk) {
  const raw = String((lk && lk.label) || "").trim();
  const url = String((lk && lk.url) || "").trim();
  if (raw && !/^https?:\/\//i.test(raw)) return raw;
  const m = url.match(/^https?:\/\/(?:[^/]+\.)?linear\.app\/[^/]+\/(project|issue)\/([^/?#]+)/i);
  if (m) {
    if (m[1].toLowerCase() === "issue") return m[2].toUpperCase();
    const slug = m[2].replace(/-[0-9a-f]{8,}$/i, "").replace(/-/g, " ").trim();
    if (slug) return slug.charAt(0).toUpperCase() + slug.slice(1);
  }
  return raw || url || "Link";
}

function renderLinksRow(t, idPrefix, code, links) {
  const valid = (Array.isArray(links) ? links : []).filter((lk) => lk && safeHttpUrl(lk.url));
  if (!valid.length) return null;
  return h_flex()
    .flex_wrap()
    .gap(4)
    .children(
      valid.slice(0, 6).map((lk, idx) =>
        h_flex()
          .id(`${idPrefix}-lk-${code}-${idx}`)
          .px(8)
          .py(4)
          .gap(4)
          .items_center()
          .rounded(999)
          .bg(t.raised)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover || t.selected || t.raised))
          .on_click((_e, cx) => {
            if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
            openExternalUrl(lk.url);
          })
          .children([linkMarkEl(lk.url, t.foreground)].filter(Boolean))
          .child(div().text_size(typeScale().sub).text_color(t.foreground).truncate().child(prettyLinkLabel(lk).slice(0, 36)))
          .child(iconEl("external-link", 10, t.muted)),
      ),
    );
}

function renderCopyCodeCard(v, t, idPrefix, code, keySuffix, label, snippet) {
  const ts = typeScale();
  const copyKey = `${code}:${keySuffix}`;
  const copied = v.copiedKey === copyKey;
  const text = String(snippet || "");
  const preview = text.length > 360 ? `${text.slice(0, 357)}...` : text;
  return v_flex()
    .rounded(6)
    .bg(t.chrome || t.canvas || t.background)
    .border_1()
    .border_color(t.border)
    .p(8)
    .gap(4)
    .child(
      h_flex()
        .items_center()
        .justify_between()
        .gap(8)
        .child(div().text_size(ts.pill).font_semibold().text_color(t.muted).truncate().child(label || "Snippet"))
        .child(
          h_flex()
            .id(`${idPrefix}-copy-${code}-${keySuffix}`)
            .px(8)
            .py(2)
            .gap(4)
            .items_center()
            .rounded(6)
            .bg(copied ? tint(t.done || t.foreground, "28") : t.raised)
            .cursor_pointer()
            .hover((s) => s.bg(t.hover || t.selected || t.raised))
            .on_click((_e, cx) => {
              if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
              v.handleCopy(copyKey, text, cx);
            })
            .child(iconEl(copied ? "check" : "copy", 11, copied ? (t.done || t.foreground) : t.foreground))
            .child(div().text_size(ts.pill).font_semibold().text_color(copied ? (t.done || t.foreground) : t.foreground).child(copied ? "Copied" : "Copy")),
        ),
    )
    .child(div().text_size(ts.code).text_color(t.foreground).child(preview));
}

function renderQuoteCallout(v, t, idPrefix, code, keySuffix, quoteText) {
  const ts = typeScale();
  const copyKey = `${code}:${keySuffix}`;
  const copied = v.copiedKey === copyKey;
  const text = String(quoteText || "").trim();
  if (!text) return null;
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const hasBullets = lines.some((l) => /^[•\-*]\s+/.test(l));
  const bodyEl = hasBullets
    ? v_flex()
        .gap(6)
        .children(
          lines.map((line) => {
            if (/^[•\-*]\s+/.test(line)) {
              const clean = line.replace(/^[•\-*]\s+/, "").replace(/\*\*([^*]+)\*\*/g, "$1");
              return h_flex()
                .items_start()
                .gap(8)
                .child(div().text_size(ts.body).font_semibold().text_color(t.muted).flex_none().child("•"))
                .child(div().flex_1().min_w(0).text_size(ts.body).text_color(t.foreground).child(clean));
            }
            const clean = line.replace(/^#{1,3}\s+/, "").replace(/\*\*([^*]+)\*\*/g, "$1");
            return div().text_size(ts.body).font_semibold().text_color(t.foreground).child(clean);
          }),
        )
    : div().text_size(ts.body).text_color(t.foreground).child(text);
  return h_flex()
    .rounded(6)
    .bg(t.raised)
    .items_stretch()
    .child(div().w(3).rounded(2).bg(t.muted).flex_none())
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .p(8)
        .gap(6)
        .child(
          h_flex()
            .items_center()
            .justify_between()
            .gap(8)
            .child(div().text_size(ts.pill).font_semibold().text_color(t.muted).child("Draft reply"))
            .child(
              h_flex()
                .id(`${idPrefix}-quote-copy-${code}-${keySuffix}`)
                .px(8)
                .py(2)
                .gap(4)
                .items_center()
                .rounded(6)
                .bg(copied ? tint(t.done || t.foreground, "28") : t.background)
                .cursor_pointer()
                .hover((s) => s.bg(t.hover || t.selected || t.raised))
                .on_click((_e, cx) => {
                  if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
                  v.handleCopy(copyKey, text, cx);
                })
                .child(iconEl(copied ? "check" : "copy", 11, copied ? (t.done || t.foreground) : t.foreground))
                .child(div().text_size(ts.pill).font_semibold().text_color(copied ? (t.done || t.foreground) : t.foreground).child(copied ? "Copied" : "Copy")),
            ),
        )
        .child(bodyEl),
    );
}

/**
 * Render structured context_blocks[] natively in GPUI using the centralized typeScale():
 *   - heading: ts.heading semibold
 *   - paragraph / list / quote: ts.body (1:1 locked to terminal base)
 *   - code: ts.code with inline 1-click Copy
 */
function renderContextBlocks(v, t, idPrefix, code, blocks) {
  if (!Array.isArray(blocks) || !blocks.length) return null;
  const ts = typeScale();
  const children = [];
  blocks.forEach((blk, idx) => {
    if (!blk || typeof blk !== "object") return;
    if (blk.type === "heading" && blk.text) {
      children.push(
        div()
          .pt(idx > 0 ? 4 : 0)
          .text_size(ts.heading)
          .font_semibold()
          .text_color(t.foreground)
          .child(String(blk.text)),
      );
    } else if (blk.type === "paragraph" && blk.text) {
      children.push(div().text_size(ts.body).text_color(t.foreground).child(String(blk.text)));
    } else if (blk.type === "list" && Array.isArray(blk.items) && blk.items.length) {
      children.push(
        v_flex()
          .gap(4)
          .children(
            blk.items.map((entry, itemIdx) =>
              h_flex()
                .items_start()
                .gap(8)
                .child(
                  div()
                    .text_size(ts.body)
                    .font_semibold()
                    .text_color(t.muted)
                    .flex_none()
                    .child(blk.ordered ? `${itemIdx + 1}.` : "•"),
                )
                .child(div().flex_1().min_w(0).text_size(ts.body).text_color(t.foreground).child(String(entry))),
            ),
          ),
      );
    } else if (blk.type === "code" && blk.code) {
      children.push(renderCopyCodeCard(v, t, idPrefix, code, `ctx-blk-${idx}`, blk.label || "Snippet", blk.code));
    } else if (blk.type === "quote" && blk.text) {
      const qEl = renderQuoteCallout(v, t, idPrefix, code, `ctx-q-${idx}`, blk.text);
      if (qEl) children.push(qEl);
    }
  });
  if (!children.length) return null;
  return v_flex().gap(8).children(children);
}

function renderBodyOnlyCopyBlocks(v, t, idPrefix, item) {
  const blocks = extractCopyBlocks(item.body);
  if (!blocks.length) return null;
  return v_flex()
    .gap(8)
    .children(
      blocks.map((blk, idx) =>
        renderCopyCodeCard(v, t, idPrefix, item.code, `body-blk-${idx}`, blk.label || "Snippet", blk.code ?? blk.text ?? ""),
      ),
    );
}

/**
 * Clean numbered steps (1. 2. 3.) rendered inside Card Detail ONLY — zero checkboxes.
 */
function renderNumberedSteps(t, sc, idPrefix, item) {
  const steps = normalizeActionMeta(item?.action_meta).steps;
  if (!steps.length) return null;
  const ts = typeScale();
  return v_flex()
    .gap(8)
    .children(
      steps.map((stepText, idx) =>
        h_flex()
          .id(`${idPrefix}-step-${item.code}-${idx}`)
          .items_start()
          .gap(8)
          .px(8)
          .py(4)
          .rounded(6)
          .bg(t.raised)
          .child(
            h_flex()
              .size(20)
              .mt(1)
              .flex_none()
              .items_center()
              .justify_center()
              .bg(tint(sc.action, "21"))
              .border_1()
              .border_color(tint(sc.action, "57"))
              .child(div().text_size(ts.pill).font_bold().text_color(sc.actionInk).child(String(idx + 1))),
          )
          .child(
            div()
              .flex_1()
              .min_w(0)
              .text_size(ts.body)
              .text_color(t.foreground)
              .child(stepText),
          ),
      ),
    );
}

/** Composer attachment set (created by the open handler, never here). */
function composerSet(map, code) {
  return map && Object.prototype.hasOwnProperty.call(map, code) ? map[code] : null;
}

function renderInlineReplyComposer(v, t, item) {
  if (v.replyOpenCode !== item.code) return null;
  const atts = composerSet(v.replyAttachments, item.code);
  const chips = renderQuickSteerChips(v, t, item);
  return withDropTarget(v_flex().id(`reply-box-${item.code}`), v, atts)
    .pt(8)
    .gap(8)
    .border_t(1)
    .border_color(t.border)
    .on_click((_e, cx) => {
      if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
    })
    .when(Boolean(chips), (el) => el.child(chips))
    .child(styledInputField(t, Input.new(v.replyInput)))
    .when(Boolean(atts), (el) => el.child(renderAttachmentBar(v, t, atts, `reply-${item.code}`)))
    .child(
      h_flex()
        .justify_between()
        .items_center()
        .gap(8)
        .child(
          actionButton(t, {
            id: `reply-cancel-${item.code}`,
            label: "Cancel",
            variant: "secondary",
            onClick: (_e, cx) => v.closeReply(cx),
          }),
        )
        .child(
          actionButton(t, {
            id: `reply-send-${item.code}`,
            label: "Send reply",
            variant: "primary",
            disabled: v.busyCode === item.code || Boolean(atts?.busy),
            onClick: (_e, cx) => v.submitReply(item, "steer", cx),
          }),
        ),
    );
}

function renderSnoozeStrip(v, t, item) {
  if (v.snoozeOpenCode !== item.code) return null;
  return h_flex()
    .id(`snooze-strip-${item.code}`)
    .pt(8)
    .gap(4)
    .flex_wrap()
    .items_center()
    .border_t(1)
    .border_color(t.border)
    .on_click((_e, cx) => {
      if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
    })
    .child(div().text_size(typeScale().sub).text_color(t.muted).pr(4).child("Snooze:"))
    .children(
      SNOOZE_PRESETS.map((p) =>
        actionButton(t, {
          id: `snz-${item.code}-${p.id}`,
          label: p.label,
          variant: "secondary",
          disabled: v.busyCode === item.code,
          onClick: (_e, cx) => v.handleSnooze(item, p.id, cx),
        }),
      ),
    );
}

/** Kind badge for a card / row header: severity badge, r6 ACTION tag, or a tint pill (FYI, Detail DECISION). */
export function kindBadge(t, sc, { badgeLabel, badgeColor, sev = null, size = null }) {
  if (sev) return sevBadge(t, sc, sev, { size });
  if (badgeLabel === "ACTION") {
    return pill(t, "ACTION", { fg: sc.actionInk || sc.action, bg: tint(sc.action, "21"), border: tint(sc.action, "57"), shape: "tag", size });
  }
  if (badgeLabel === "FYI") return pill(t, "FYI", { fg: t.muted, bg: t.raised, size });
  return pill(t, badgeLabel, { fg: badgeColor, bg: tint(badgeColor, "20"), size });
}

function renderPlaybookTag(v, t, idPrefix, item) {
  const ref = routineRefOf(item);
  if (!ref) return null;
  const code = String(item?.code || "");
  const live = Boolean(v && typeof v.hasLiveRoutine === "function" && v.hasLiveRoutine(ref.owner, ref.id) && typeof v.openPlaybook === "function");
  const tag = h_flex()
    .id(`${idPrefix}-playbook-${code}`)
    .items_center()
    .gap(4)
    .flex_none()
    .child(div().text_size(typeScale().pill).text_color(t.muted).opacity(0.45).child("·"))
    .child(iconEl("playbook", 12, t.muted))
    .child(div().text_size(typeScale().pill).text_color(t.muted).child(ref.id));
  if (live) {
    tag
      .cursor_pointer()
      .hover((st) => st.opacity(0.82))
      .on_click((_e, cx) => {
        if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
        v.openPlaybook(ref.owner, ref.id, cx);
      });
  }
  return tag;
}

/**
 * Card header. Feed (`idPrefix === "card"`): a Decision is owner + age only (no DECISION pill, no
 * card code); Action / Alert / FYI lead with their kind badge. Detail keeps the kind pill and code.
 */
function renderCardHeader(t, sc, idPrefix, item, workspaces, { v = null, badgeLabel, badgeColor, secondaryBadge = "", hintLabel = "", extraChip = null, sev = null, showCode = idPrefix !== "card" }) {
  const feed = idPrefix === "card";
  const jumpChip = renderJumpChip(t, idPrefix, item, workspaces);
  const pbTag = renderPlaybookTag(v, t, idPrefix, item);
  const age = relativeTime(item.created_at);
  const showKind = !(feed && badgeLabel === "DECISION");
  const modelMark = providerMarkEl(providerMark(item, { showLegacy: false }), t.foreground, 14);

  return h_flex()
    .w_full()
    .items_center()
    .justify_between()
    .gap(8)
    .flex_wrap()
    .child(
      h_flex()
        .items_center()
        .gap(6)
        .flex_wrap()
        .min_w(0)
        .flex_1()
        .when(showKind, (el) => el.child(kindBadge(t, sc, { badgeLabel, badgeColor, sev })))
        .when(Boolean(secondaryBadge), (el) => el.child(pill(t, secondaryBadge, { fg: t.muted, bg: sc.accentTint })))
        .child(ownerBadge(t, item.owner, workspaces, { id: `${idPrefix}-owner-${item.code}` }))
        .when(Boolean(modelMark), (el) => el.child(modelMark))
        .when(Boolean(pbTag), (el) => el.child(pbTag))
        .when(showCode, (el) => el.child(div().text_size(typeScale().pill).text_color(t.dim || t.muted).flex_none().child(String(item.code || ""))))
        .when(Boolean(hintLabel), (el) => el.child(pill(t, hintLabel, { fg: t.muted, bg: t.raised })))
        .when(Boolean(extraChip), (el) => el.child(extraChip)),
    )
    .child(
      h_flex()
        .items_center()
        .gap(4)
        .flex_none()
        .when(Boolean(jumpChip), (el) => el.child(jumpChip))
        .when(Boolean(age), (el) => el.child(div().text_size(typeScale().sub).text_color(t.muted).child(age))),
    );
}

function renderHandoffButton(v, t, sc, idPrefix, item) {
  const code = String(item?.code || "").trim();
  if (!isValidHandoffCode(code)) return null;
  const target = resolveHandoffTarget(v);
  if (!target) return null;
  const sending = v.handoffBusy.has(code);
  const sent = v.handoffSentKey === `${code}:${target.terminal}`;
  const compact = isCompactMissionWidth(v.missionWidth);
  const label = sending ? "Sending…" : sent ? "Sent ✓" : handoffButtonLabel(item, target, { compact });
  return actionButton(t, {
    id: `${idPrefix}-handoff-${code}`,
    label,
    icon: sent ? "check" : "terminal",
    variant: "secondary",
    disabled: sending || v.busyCode === code,
    onClick: (_e, cx) => v.handleCardHandoff(item, cx),
  });
}

function renderPrimitiveControls(v, t, sc, idPrefix, item, { inDetail = false, isParked = false } = {}) {
  const code = item.code;
  const busy = v.busyCode === code;
  const handoffBtn = inDetail ? renderHandoffButton(v, t, sc, idPrefix, item) : null;

  // 1. Living Alert controls
  if (isAlertItem(item)) {
    const meta = item.alert_meta || {};
    const isResolved = String(meta.severity || "").toLowerCase() === "resolved";
    const hasSentry = Boolean(
      (Array.isArray(item.links) && item.links.some((lk) => /sentry\.io/i.test(String(lk?.url || ""))))
      || meta.sentry_issue_id
      || meta.short_id,
    );
    // A closeout is (workspace, code): with a code storedCardCode refuses, or no workspace, handleAlertCloseout
    // would send nothing, so the button is not drawn at all.
    const canClose = Boolean(storedCardCode(code)) && typeof item.owner === "string" && Boolean(item.owner);
    return v_flex()
      .gap(8)
      .child(
        h_flex()
          .gap(8)
          .flex_wrap()
          .child(
            actionButton(t, {
              id: `${idPrefix}-ack-${code}`,
              label: "Got it",
              icon: "check",
              variant: "primary",
              disabled: busy,
              onClick: (_e, cx) => v.handleDecide(item, "ack", "", cx),
            }),
          )
          .child(
            actionButton(t, {
              id: `${idPrefix}-reply-${code}`,
              label: "Reply",
              variant: "secondary",
              disabled: busy,
              onClick: (_e, cx) => v.openReply(code, cx),
            }),
          )
          .when(Boolean(handoffBtn), (el) => el.child(handoffBtn))
          .when(hasSentry && !isResolved && canClose, (el) =>
            el.child(
              actionButton(t, {
                id: `${idPrefix}-sentry-close-${code}`,
                label: "Close in Sentry",
                variant: "outlinePill",
                disabled: busy,
                onClick: (_e, cx) => v.handleAlertCloseout(item, cx),
              }),
            ),
          ),
      );
  }

  // 2. Action primitive controls (HS175)
  if (item.kind === "action") {
    const parkLabel = isParked ? "Move to deck" : "Save for later";
    return h_flex()
      .gap(8)
      .flex_wrap()
      .child(
        actionButton(t, {
          id: `${idPrefix}-done-${code}`,
          label: "Done",
          icon: "check",
          variant: "action",
          disabled: busy,
          onClick: (_e, cx) => v.handleDecide(item, "done", "", cx),
        }),
      )
      .when(Boolean(handoffBtn), (el) => el.child(handoffBtn))
      .child(
        actionButton(t, {
          id: `${idPrefix}-park-${code}`,
          label: parkLabel,
          icon: "bookmark",
          variant: "secondary",
          disabled: busy,
          onClick: (_e, cx) => v.handleParkAction(item, !isParked, cx),
        }),
      )
      .child(
        actionButton(t, {
          id: `${idPrefix}-shell-${code}`,
          label: "Open shell",
          variant: "secondary",
          onClick: () => openActionShell(code),
        }),
      )
      .child(
        actionButton(t, {
          id: `${idPrefix}-reply-${code}`,
          label: "Reply",
          variant: "secondary",
          disabled: busy,
          onClick: (_e, cx) => v.openReply(code, cx),
        }),
      );
  }

  // 3. FYI / Notice primitive controls
  if (item.kind === "notice") {
    return h_flex()
      .gap(8)
      .flex_wrap()
      .child(
        actionButton(t, {
          id: `${idPrefix}-gotit-${code}`,
          label: "Got it",
          icon: "check",
          variant: "primary",
          disabled: busy,
          onClick: (_e, cx) => v.handleDecide(item, "ack", "", cx),
        }),
      )
      .child(
        actionButton(t, {
          id: `${idPrefix}-reply-${code}`,
          label: "Reply",
          variant: "secondary",
          disabled: busy,
          onClick: (_e, cx) => v.openReply(code, cx),
        }),
      )
      .when(Boolean(handoffBtn), (el) => el.child(handoffBtn));
  }

  // 4. Decision (question) controls: A/B/C options OR Yes/No
  const opts = sortOptions(item.options);
  if (opts.length) {
    return v_flex()
      .gap(6)
      .children(
        opts.map((rawOpt, idx) => {
          const opt = parseOptionDisplay(rawOpt);
          // Hairline rows; the recommended row gets the neutral accent wash + accent-line, and the
          // single violet mark lives on its square keycap and the REC text only.
          return h_flex()
            .id(`${idPrefix}-opt-${code}-${idx}`)
            .w_full()
            .min_h(44)
            .px(12)
            .py(10)
            .gap(10)
            .items_center()
            .rounded(8)
            .bg(opt.isRec ? sc.accentWash : t.raised)
            .border_1()
            .border_color(opt.isRec ? sc.accentLine : t.border)
            .cursor_pointer()
            .hover((s) => s.bg(t.hover || t.selected || t.raised))
            .on_click((_e, cx) => {
              if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
              if (!busy) v.handleDecide(item, "option", `${opt.key}: ${opt.raw}`, cx, { intent: "decision" });
            })
            .child(
              // One-letter keys keep the 24px square; multi-letter keys (EDIT, HOLD) grow into a pill.
              (String(opt.key || "").length > 1
                ? h_flex().id(`${idPrefix}-opt-key-${code}-${idx}`).h(24).min_w(24).px(5)
                : h_flex().id(`${idPrefix}-opt-key-${code}-${idx}`).size(24))
                .flex_none()
                .items_center()
                .justify_center()
                .bg(opt.isRec ? sc.rec : t.background)
                .border_1()
                .border_color(opt.isRec ? sc.rec : t.border)
                .child(div().text_size(typeScale().sub).font_bold().text_color(opt.isRec ? (t.canvas || t.background) : t.foreground).child(opt.key)),
            )
            .child(
              v_flex()
                .flex_1()
                .min_w(0)
                .gap(2)
                .child(
                  h_flex()
                    .items_center()
                    .gap(8)
                    .child(div().flex_1().min_w(0).text_size(typeScale().body).text_color(t.foreground).child(opt.cleanLabel))
                    .when(opt.isRec, (el) => el.child(div().id(`${idPrefix}-opt-rec-${code}-${idx}`).flex_none().text_size(typeScale().pill).font_bold().text_color(sc.rec).child("REC"))),
                )
                .when(Boolean(opt.detail), (el) =>
                  el.child(div().text_size(typeScale().sub).text_color(t.muted).child(opt.detail)),
                ),
            );
        }),
      )
      .child(
        h_flex()
          .gap(8)
          .pt(4)
          .flex_wrap()
          .child(
            actionButton(t, {
              id: `${idPrefix}-steer-${code}`,
              label: "Reply",
              variant: "secondary",
              disabled: busy,
              onClick: (_e, cx) => v.openReply(code, cx),
            }),
          )
          .when(Boolean(handoffBtn), (el) => el.child(handoffBtn))
          .when(!inDetail, (el) =>
            el.child(
              actionButton(t, {
                id: `${idPrefix}-snooze-${code}`,
                label: "Snooze",
                icon: "snooze-clock",
                variant: "quiet",
                disabled: busy,
                onClick: (_e, cx) => v.toggleSnooze(code, cx),
              }),
            ),
          ),
      );
  }

  return h_flex()
    .gap(8)
    .flex_wrap()
    .child(
      actionButton(t, {
        id: `${idPrefix}-yes-${code}`,
        label: "Yes",
        icon: "check",
        variant: "primary",
        disabled: busy,
        onClick: (_e, cx) => v.handleDecide(item, "yes", "", cx),
      }),
    )
    .child(
      actionButton(t, {
        id: `${idPrefix}-no-${code}`,
        label: "No",
        variant: "quiet",
        disabled: busy,
        onClick: (_e, cx) => v.handleDecide(item, "no", "", cx),
      }),
    )
    .child(
      actionButton(t, {
        id: `${idPrefix}-reply-${code}`,
        label: "Reply",
        variant: "secondary",
        disabled: busy,
        onClick: (_e, cx) => v.openReply(code, cx),
      }),
    )
    .when(Boolean(handoffBtn), (el) => el.child(handoffBtn))
    .when(!inDetail, (el) =>
      el.child(
        actionButton(t, {
          id: `${idPrefix}-snooze-${code}`,
          label: "Snooze",
          icon: "snooze-clock",
          variant: "quiet",
          disabled: busy,
          onClick: (_e, cx) => v.toggleSnooze(code, cx),
        }),
      ),
    );
}

/**
 * Render one active deck card for any of the 4 Steer primitives.
 */
export function renderCard(v, t, item, { workspaces = [], isParked = false, selected = false } = {}) {
  const sc = semanticColors(t);
  const code = item.code;
  const alert = isAlertItem(item);
  const action = item.kind === "action";
  const notice = item.kind === "notice";

  let railColor = null;
  let badgeLabel = "DECISION";
  let badgeColor = sc.decision;
  let secondaryBadge = "";
  let hintLabel = "";
  let sev = null;

  if (alert) {
    sev = alertSeverityInfo(item.alert_meta, sc);
    railColor = sev.color;
    badgeLabel = sev.label;
    badgeColor = sev.color;
    secondaryBadge = "ALERT";
  } else if (action) {
    railColor = sc.action;
    badgeLabel = "ACTION";
    badgeColor = sc.action;
    hintLabel = String(item.action_meta?.hint || "").trim();
  } else if (notice) {
    badgeLabel = "FYI";
    badgeColor = sc.fyi;
  } else if (item.urgency === "urgent") {
    railColor = sc.alertUrgent;
  }

  const stale = isStaleDecision(item);
  const staleChip = stale
    ? h_flex()
      .id(`card-refresh-${code}`)
      .gap(4)
      .items_center()
      .px(8)
      .py(2)
      .rounded(999)
      .bg(sc.badgeBg(sc.alertWatch))
      .cursor_pointer()
      .on_click((_e, cx) => {
        if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
        v.applyQuickSteer(item, quickSteerChips(item)[0], cx);
      })
      .child(div().text_size(typeScale().pill).font_semibold().text_color(sc.watchInk).child(`Stale ${relativeTime(item.created_at)} ·`))
      .child(intentIconEl("freshness", sc.watchInk))
      .child(div().text_size(typeScale().pill).font_semibold().text_color(sc.watchInk).child("Refresh"))
    : null;

  const ts = typeScale();
  // Dither .card: 15 / 16 / 14 padding, 16.5px bold subject, body-ink prose.
  const cardBg = alert && railColor ? mixHex(t.background, railColor, 0.06) : t.background;
  const bodyCol = v_flex()
    .id(`steer-card-body-${code}`)
    .flex_1()
    .min_w(0)
    .pt(15)
    .px(16)
    .pb(14)
    .gap(8)
    .when(Boolean(railColor), (el) => el.rounded(9).bg(cardBg))
    .child(renderCardHeader(t, sc, "card", item, workspaces, { v, badgeLabel, badgeColor, secondaryBadge, hintLabel, extraChip: staleChip, sev }))
    .child(div().text_size(ts.subject).font_bold().text_color(t.foreground).child(String(item.subject || "(untitled)")));

  if (alert) {
    const meta = item.alert_meta || {};
    const metrics = alertMetricsParts(meta, false);
    if (metrics.length) {
      bodyCol.child(div().text_size(ts.sub).text_color(t.muted).child(metrics.join(" · ")));
    }
    const bdBody = String(meta?.breakdown?.body || "").trim();
    const breakdownText = bdBody || String(item.body || "").trim() || "Alert active — awaiting breakdown.";
    // Neutral callout (Dither .alert-breakdown): matte surface + hairline, muted uppercase head.
    bodyCol.child(
      v_flex()
        .id(`card-breakdown-${code}`)
        .px(12)
        .py(10)
        .gap(4)
        .rounded(12)
        .bg(t.raised)
        .border_1()
        .border_color(t.input || t.border)
        .child(div().text_size(ts.pill).font_bold().text_color(t.muted).child(bdBody ? "PLAIN-ENGLISH BREAKDOWN" : "STATUS"))
        .child(div().text_size(ts.body).text_color(sc.body).child(breakdownText)),
    );
  } else if (action) {
    // Tier 1 (Feed/Drawer): strictly compact — 1-line Unblocks OR feed_summary + compact detail cue.
    // Never dump numbered steps, link rows, or fenced code blocks onto the feed card.
    // Both rows are hairline-top dividers inside the card, never boxes within the box.
    const am = normalizeActionMeta(item.action_meta);
    if (am.unblocks) {
      bodyCol.child(
        v_flex()
          .id(`card-unblocks-${code}`)
          .pt(8)
          .gap(2)
          .border_t(1)
          .border_color(t.border)
          .child(div().text_size(ts.pill).font_semibold().text_color(sc.actionInk).child("Unblocks:"))
          .child(div().text_size(ts.sub).text_color(t.foreground).truncate().child(am.unblocks)),
      );
    } else {
      const summary = buildFeedSummary(item);
      if (summary) {
        bodyCol.child(div().text_size(ts.body).text_color(sc.body).truncate().child(summary));
      }
    }
    const cue = buildActionFeedCue(item);
    if (cue) {
      bodyCol.child(
        h_flex()
          .id(`card-cue-${code}`)
          .pt(8)
          .items_center()
          .justify_between()
          .gap(8)
          .border_t(1)
          .border_color(t.border)
          .child(div().flex_1().min_w(0).text_size(ts.sub).font_semibold().text_color(t.muted).truncate().child(cue))
          .child(iconEl("chevron-right", 11, sc.action)),
      );
    }
  } else {
    const summary = buildFeedSummary(item);
    if (summary) {
      bodyCol.child(div().text_size(ts.body).text_color(sc.body).child(summary));
    }
  }

  if (item.has_media && Number(item.media_count) > 0) {
    bodyCol.child(
      div()
        .text_size(ts.sub)
        .text_color(t.muted)
        .child(`${item.media_count} ${item.media_count === 1 ? "attachment" : "attachments"} — open card for details`),
    );
  }

  bodyCol.child(renderPrimitiveControls(v, t, sc, "card", item, { inDetail: false, isParked }));

  const replyBox = renderInlineReplyComposer(v, t, item);
  if (replyBox) bodyCol.child(replyBox);

  const snoozeStrip = renderSnoozeStrip(v, t, item);
  if (snoozeStrip) bodyCol.child(snoozeStrip);

  // Rail (Dither border-left): the shell paints the rail hue and the r9 body sits 3px in, so the
  // rail follows the card's rounded corners instead of a separate inset bar.
  return h_flex()
    .id(`steer-card-${code}`)
    .w_full()
    .items_stretch()
    .rounded(10)
    .bg(railColor || t.background)
    .when(Boolean(railColor), (el) => el.pl(3))
    .border_1()
    .border_color(selected ? sc.selection : t.border)
    .cursor_pointer()
    .hover((s) => s.border_color(selected ? sc.selection : (t.input || t.border)))
    .on_click((_e, cx) => v.openDetail(code, cx))
    .child(bodyCol);
}

const THREAD_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "6:04 PM" for today, else "Dec 7": the Thread meta line's quiet time. "" for a missing/bad stamp. */
export function threadTime(ts, now = new Date()) {
  const d = ts ? new Date(ts) : null;
  if (!d || Number.isNaN(d.getTime())) return "";
  if (d.toDateString() !== now.toDateString()) return `${THREAD_MONTHS[d.getMonth()]} ${d.getDate()}`;
  const h = d.getHours() % 12 || 12;
  return `${h}:${String(d.getMinutes()).padStart(2, "0")} ${d.getHours() < 12 ? "AM" : "PM"}`;
}

/** One typographic meta line: who + mark · [shape] word · time (one glyph per line). */
function threadMetaLine(t, ts, { id, who, mark = null, glyph = null, word = "", at = "" }) {
  const time = threadTime(at);
  const sep = () => div().text_size(ts.pill).text_color(t.dim || t.muted).child("·");
  const row = h_flex().id(id).gap(4).items_center().min_w(0)
    .child(div().text_size(ts.pill).text_color(t.muted).truncate().child(who));
  if (mark) row.child(mark);
  if (word) {
    row.child(sep());
    if (glyph) row.child(glyph);
    row.child(div().flex_none().text_size(ts.pill).font_semibold().text_color(t.foreground).child(word));
  }
  if (time) row.child(sep()).child(div().flex_none().text_size(ts.pill).text_color(t.muted).child(time));
  return row;
}

/**
 * Detail Thread, newest turn first (SteerCore.threadTimeline): each agent turn reads "<Team>[mark] · Decision ·
 * time" over its subject; an answered turn adds "You · [shape] Word · time" over the reply, under its card. The 2
 * newest turns show and older ones fold behind "Show N earlier" (v.threadEarlierCode keeps the open card's
 * choice across polls; openDetail clears it on another card). Row ids keep the turn's chronological index.
 */
function renderThreadTrail(v, t, sc, item) {
  const ts = typeScale();
  const code = item.code;
  const thread = item.thread;
  const codes = new Set(thread.map((e) => e.code));
  const rootCode = (thread.find((e) => e.kind !== "dump" && !(e.parent_code && codes.has(e.parent_code))) || {}).code;
  const team = workspaceLabel(item.owner, v.workspaces);
  const tl = threadTimeline(thread, code, v.threadEarlierCode === code);
  const toggle = tl.toggle && div()
    .id(`detail-thread-${code}-earlier`)
    .py(6)
    .text_size(ts.sub)
    .font_semibold()
    .text_color(t.muted)
    .cursor_pointer()
    .hover((s) => s.text_color(t.foreground))
    .on_click((_e, cx) => {
      v.threadEarlierCode = v.threadEarlierCode === code ? null : code;
      cx.notify();
    })
    .child(tl.toggle.label);
  // `current` (SteerCore.threadTimeline) marks the open card: codes match case-insensitively, and only there.
  const rows = (turns) => turns.map(({ entry, index: idx, current }) => {
    const isDump = entry.kind === "dump";
    const agent = isDump ? { word: "" } : threadTurnMeta(entry, { isRoot: entry.code === rootCode });
    const reply = !isDump && entry.state === "answered" && entry.reply ? (stripWirePrefix(entry.reply) || String(entry.reply)) : "";
    const you = reply ? threadTurnMeta(entry, { operator: true }) : null;
    const tag = current ? "Active" : (entry.state === "folded" ? "Folded" : "");
    const body = v_flex()
      .flex_1()
      .min_w(0)
      .gap(1)
      .child(threadMetaLine(t, ts, {
        id: `detail-thread-${code}-${idx}-meta`,
        who: isDump ? "You" : team,
        mark: isDump ? null : providerMarkEl(providerMark(entry), t.muted),
        word: agent.word,
        at: entry.created_at,
      }))
      .child(div().text_size(ts.sub).text_color(t.foreground).truncate().child(String(entry.subject || "")));
    if (you) {
      body
        .child(div().h(4))
        .child(threadMetaLine(t, ts, {
          id: `detail-thread-${code}-${idx}-you`,
          who: "You",
          glyph: intentIconEl(you.icon, t.foreground),
          word: you.word || "Steer",
          at: entry.resolved_at,
        }))
        .child(div().text_size(ts.sub).text_color(t.foreground).truncate().child(reply));
    }
    const codeEl = div()
      .min_w(52)
      .flex_none()
      .text_size(ts.pill)
      .font_semibold()
      .text_color(current ? sc.rec : t.dim || t.muted)
      .child(String(entry.code || ""));
    if (typeof codeEl.whitespace_nowrap === "function") codeEl.whitespace_nowrap();
    // A turn opens its own card, in the workspace this thread was walked in (the open card's, exactly as it
    // arrived): a code can exist in two workspaces, and a turn never opens the other one's card.
    const turnOwner = typeof item.owner === "string" ? item.owner : "";
    return h_flex()
      .id(`detail-thread-${code}-${idx}`)
      .gap(8)
      .items_start()
      .when(!current && Boolean(turnOwner), (el) => el
        .cursor_pointer()
        .hover((s) => s.bg(t.hover || t.raised))
        .on_click((_e, cx) => v.openDetail(entry.code, cx, { owner: turnOwner })))
      .child(codeEl)
      .child(body)
      .when(Boolean(tag), (el) => el.child(div().flex_none().text_size(ts.pill).text_color(t.muted).child(tag)));
  });
  return v_flex()
    .id(`detail-thread-${code}`)
    .p(12)
    .gap(8)
    .rounded(10)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(div().text_size(ts.pill).font_semibold().text_color(t.muted).child(`Thread (${thread.length})`))
    .children(rows(tl.recent))
    .when(Boolean(toggle), (el) => el.child(toggle))
    .when(tl.expanded, (el) => el.children(rows(tl.earlier)));
}

/**
 * Full Card Detail view with Markdown context, waiting_ack banner, checklist,
 * copy blocks, thread trail, and full action controls.
 */
/**
 * Card Detail as a full-height column: a scrolling body (header, receipts, prose, steps, links,
 * media, Decision options, Context, thread) above a pinned CTA bar that holds the primary
 * controls (Action: Done / Save for later / Open shell / Reply; Alert and FYI: Got it / Reply /
 * Close in Sentry) and any open Reply, Follow-up or Fix composer, so one-click triage never
 * scrolls off a long card. Decisions keep their A/B/C options in the body above Context.
 * The caller gives it a bounded-height slot; it scrolls itself.
 */
/**
 * Card Detail: the quiet cross-card `>_` (no border or fill, muted mono glyph, 30px) that opens Quick Dump
 * to the System team with { kind: "card", id: code } and no starter chips. Hidden on System cards, on
 * 1-workspace installs and for anything that is not a valid card code.
 */
export function detailSysButton(v, t, item, workspaces = []) {
  const ws = Array.isArray(workspaces) ? workspaces : [];
  const sys = systemOwnerId(ws);
  const code = String(item?.code || "");
  if (!sys || ws.length < 2 || !item || item.owner === sys) return null;
  if (typeof v?.openContextDump !== "function" || !cleanContextRef({ kind: "card", id: code })) return null;
  return h_flex()
    .id("steer-detail-sys")
    .flex_none()
    .size(30)
    .items_center()
    .justify_center()
    .rounded(99)
    .cursor_pointer()
    .hover((st) => st.bg(t.raised))
    .on_click((_e, cx) => {
      if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
      v.openContextDump({ kind: "card", id: code }, { owner: sys, label: `${code} · ${workspaceLabel(item.owner, ws)}` });
    })
    .child(div().text_size(typeScale().sub).font_bold().text_color(t.muted).child(">_"));
}

/** Risk Strip: low = hairline on the canvas, med/high = the watch/urgent badge fill + AA ink (sevBadge pairs). */
function renderRiskStrip(t, sc, ts, code, risk) {
  return h_flex()
    .id(`detail-risk-${code}`)
    .w_full()
    .gap(6)
    .children(risk.axes.map((a) => {
      const bar = a.level === "high" ? sc.alertUrgent : a.level === "med" ? sc.alertWatch : null;
      const ink = a.level === "high" ? sc.urgentInk : a.level === "med" ? sc.watchInk : t.foreground;
      let cell = v_flex().flex_1().min_w(0).px(8).py(6).gap(1).rounded(8);
      cell = bar ? cell.bg(sc.badgeBg(bar)) : cell.bg(t.background).border_1().border_color(t.border);
      return cell
        .child(div().text_size(ts.pill).font_bold().text_color(bar ? ink : t.muted).child(a.label.toUpperCase()))
        .child(div().text_size(ts.body).font_semibold().text_color(ink).truncate()
          .child(a.value.charAt(0).toUpperCase() + a.value.slice(1)));
    }));
}

export function renderDetailView(v, t, item, { workspaces = [], isParked = false, embedded = false, closeable = false, compact = false, pad = 16, containerW = 0 } = {}) {
  const sc = semanticColors(t);
  const code = item.code;
  const alert = isAlertItem(item);
  const action = item.kind === "action";
  const notice = item.kind === "notice";

  let railColor = null;
  let badgeLabel = "DECISION";
  let badgeColor = sc.decision;
  let secondaryBadge = "";
  let hintLabel = "";
  let sev = null;
  if (alert) {
    sev = alertSeverityInfo(item.alert_meta, sc);
    railColor = sev.color;
    badgeLabel = sev.label;
    badgeColor = sev.color;
    secondaryBadge = "ALERT";
  } else if (action) {
    railColor = sc.action;
    badgeLabel = "ACTION";
    badgeColor = sc.action;
    hintLabel = String(item.action_meta?.hint || "").trim();
  } else if (notice) {
    badgeLabel = "FYI";
    badgeColor = sc.fyi;
  } else if (item.urgency === "urgent") {
    railColor = sc.alertUrgent;
  }

  const decision = isDecisionItem(item);
  const isClosedItem = Boolean(item.status && item.status !== "open");
  const inset = detailInsetPx(containerW, pad, railColor ? 3 : 0);
  const root = v_flex()
    .id("detail-body")
    .w_full()
    .flex_1()
    .min_h(0)
    .px(inset)
    .py(pad)
    .gap(12)
    .overflow_y_scrollbar()
    .when(!compact, (el) =>
      el.child(
        h_flex()
          .w_full()
          .items_center()
          .justify_between()
          .child(
            embedded && !closeable
              ? div()
              : actionButton(t, {
                id: "steer-detail-back",
                label: embedded ? "× Close" : "← Back to deck",
                variant: "secondary",
                onClick: (_e, cx) => v.closeDetail(cx),
              }),
          )
          .child(
            h_flex()
              .gap(6)
              .items_center()
              .when(Boolean(detailSysButton(v, t, item, workspaces)), (r) => r.child(detailSysButton(v, t, item, workspaces)))
              .child(div().text_size(typeScale().pill).text_color(t.dim || t.muted).child(String(code || ""))),
          ),
      ),
    )
    .child(renderCardHeader(t, sc, "detail", item, workspaces, { v, badgeLabel, badgeColor, secondaryBadge, hintLabel, sev, showCode: !compact }))
    .child(div().text_size(typeScale().title).font_bold().text_color(t.foreground).child(String(item.subject || "(untitled)")));

  const ts = typeScale();
  // First-person human receipt (unified neutral card for both Thought Dumps and replied cards)
  const isFoldedItem = Boolean(item.folded_into);
  if (item.kind === "dump") {
    const resolvedRel = item.resolved_at ? relativeTime(item.resolved_at) : "";
    const targetName = String(item.target_agent || workspaceLabel(item.owner, workspaces) || "").trim();
    const deliveryLbl = item.status === "delivered"
      ? `✓ Delivered${targetName ? ` to ${targetName}` : ""}`
      : `Queued${targetName ? ` for ${targetName}` : ""}`;
    const metaParts = [deliveryLbl, resolvedRel].filter(Boolean).join(" · ");
    root.child(
      v_flex()
        .id(`detail-dump-receipt-${code}`)
        .rounded(10)
        .bg(t.surface)
        .border_1()
        .border_color(t.border)
        .p(12)
        .child(
          h_flex()
            .items_center()
            .justify_between()
            .gap(8)
            .child(div().text_size(ts.sub).font_semibold().text_color(t.foreground).child("You sent"))
            .when(Boolean(metaParts), (el) => el.child(div().text_size(ts.pill).text_color(t.muted).child(metaParts))),
        ),
    );
  }
  const replyReceipt = (isClosedItem && !isFoldedItem && item.kind !== "dump") ? formatReplyReceipt(item) : null;
  if (replyReceipt) {
    const resolvedRel = item.resolved_at ? relativeTime(item.resolved_at) : "";
    const metaParts = [replyReceipt.delivery_label, resolvedRel].filter(Boolean).join(" · ");
    const replyBody = String(replyReceipt.clean_text || "");
    const replyLong = replyBody.length > 160 || (replyBody.match(/\n/g) || []).length >= 2;
    const replyKey = `reply:${code}`;
    const replyOpen = Boolean(v.expanded?.[replyKey]);
    const replyCollapsed = replyBody.replace(/\s+/g, " ").trim();
    const replyPreview = replyLong && !replyOpen
      ? `${(replyCollapsed.length > 155 ? replyCollapsed.slice(0, 155).replace(/\s+\S*$/, "") : replyBody.split(/\r?\n/).slice(0, 2).join(" ")).trim()}…`
      : replyBody;
    root.child(
      v_flex()
        .id(`detail-reply-receipt-${code}`)
        .rounded(10)
        .bg(t.surface)
        .border_1()
        .border_color(t.border)
        .p(12)
        .gap(4)
        .child(
          h_flex()
            .items_center()
            .justify_between()
            .gap(8)
            .child(div().text_size(ts.sub).font_semibold().text_color(t.foreground).child(replyReceipt.actor_label))
            .when(Boolean(metaParts), (el) => el.child(div().text_size(ts.pill).text_color(t.muted).child(metaParts))),
        )
        .when(Boolean(replyPreview), (el) =>
          el.child(div().text_size(ts.body).text_color(t.muted).child(replyPreview)),
        )
        .when(replyLong, (el) =>
          el.child(
            div()
              .id(`detail-reply-toggle-${code}`)
              .pt(2)
              .text_size(ts.sub)
              .font_semibold()
              .text_color(t.muted)
              .cursor_pointer()
              .on_click((_e, cx) => {
                if (!v.expanded) v.expanded = Object.create(null);
                v.expanded[replyKey] = !v.expanded[replyKey];
                cx.notify();
              })
              .child(replyOpen ? "Show less ▴" : "Show full reply ▾"),
          ),
        ),
    );
  }

  // Full multi-line agent ack update banner (zero truncation) + earlier history trail
  if (item.waiting_ack && item.waiting_ack.status) {
    const ackMark = providerMarkEl(providerMark(item.waiting_ack), t.muted);
    const ackMeta = [item.waiting_ack.sender, relativeTime(item.waiting_ack.at)].filter(Boolean).join(" · ");
    const ackHist = Array.isArray(item.waiting_ack.history)
      ? item.waiting_ack.history.filter((h) => h && typeof h.status === "string" && h.status.trim())
      : [];
    const earlier = ackHist.length > 1 ? ackHist.slice(0, -1).reverse() : [];
    const histKey = `ack-hist:${code}`;
    const histOpen = Boolean(v.expanded?.[histKey]);
    root.child(
      h_flex()
        .id(`detail-ack-${code}`)
        .items_stretch()
        .child(div().w(2).bg(sc.rec).flex_none())
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .px(12)
            .py(8)
            .gap(4)
            .bg(tint(sc.rec, "14"))
            .child(
              h_flex()
                .justify_between()
                .child(h_flex().gap(6).items_center().child(squareDot(sc.rec))
                  .child(div().text_size(ts.pill).font_semibold().text_color(t.muted).child("Agent update"))
                  .when(Boolean(ackMark), (el) => el.child(ackMark)))
                .when(Boolean(ackMeta), (el) => el.child(div().text_size(ts.pill).text_color(t.muted).child(ackMeta))),
            )
            .child(div().text_size(ts.body).text_color(t.foreground).child(String(item.waiting_ack.status)))
            .when(earlier.length > 0, (el) =>
              el
                .child(
                  div()
                    .id(`detail-ack-hist-toggle-${code}`)
                    .pt(4)
                    .text_size(ts.sub)
                    .font_semibold()
                    .text_color(t.muted)
                    .cursor_pointer()
                    .on_click((_e, cx) => {
                      if (!v.expanded) v.expanded = Object.create(null);
                      v.expanded[histKey] = !v.expanded[histKey];
                      cx.notify();
                    })
                    .child(histOpen ? `Hide earlier updates ▴` : `+${earlier.length} earlier ${earlier.length === 1 ? "update" : "updates"} ▾`),
                )
                .when(histOpen, (box) =>
                  box.child(
                    v_flex()
                      .pt(4)
                      .gap(4)
                      .border_t(1)
                      .border_color(t.border)
                      .children(
                        earlier.map((h, idx) => {
                          const mark = providerMarkEl(providerMark(h), t.muted);
                          return v_flex()
                            .id(`detail-ack-hist-${code}-${idx}`)
                            .gap(1)
                            .child(
                              h_flex().gap(4).items_center()
                                .child(div().text_size(ts.pill).text_color(t.muted)
                                  .child([h.sender, relativeTime(h.at)].filter(Boolean).join(" · ")))
                                .when(Boolean(mark), (el) => el.child(mark)),
                            )
                            .child(div().text_size(ts.sub).text_color(t.foreground).child(String(h.status)));
                        }),
                      ),
                  ),
                ),
            ),
        ),
    );
  }

  if (alert && item.alert_meta) {
    const metrics = alertMetricsParts(item.alert_meta, true);
    if (metrics.length) {
      root.child(div().text_size(ts.sub).text_color(t.muted).child(metrics.join(" · ")));
    }
    const bdBody = String(item.alert_meta?.breakdown?.body || "").trim();
    if (bdBody) {
      const bdBlocks = renderContextBlocks(v, t, "detail-bd", code, parseContextBlocks(bdBody));
      root.child(
        v_flex()
          .px(12)
          .py(8)
          .gap(4)
          .rounded(6)
          .bg(tint(badgeColor, "14"))
          .child(div().text_size(ts.pill).font_semibold().text_color(badgeColor).child("Plain-English breakdown"))
          .child(bdBlocks || div().text_size(ts.body).text_color(t.foreground).child(bdBody)),
      );
    }
  }

  if (action && item.action_meta?.unblocks) {
    // Stacked label + full-width prose so Unblocks wraps cleanly even in narrow Detail columns.
    root.child(
      v_flex()
        .id(`detail-unblocks-${code}`)
        .w_full()
        .px(12)
        .py(8)
        .gap(4)
        .rounded(6)
        .bg(tint(sc.action, "16"))
        .child(div().text_size(ts.pill).font_semibold().text_color(sc.action).child("Unblocks:"))
        .child(div().w_full().text_size(ts.body).text_color(t.foreground).child(String(item.action_meta.unblocks))),
    );
  }

  // Risk Strip (PWA .risk-strip parity): 4 equal cells under the title; the ## Risk block leaves Context below.
  const risk = parseRiskStrip(item.context);
  if (risk) root.child(renderRiskStrip(t, sc, ts, code, risk));

  const bodyProse = String(item.body || "").replace(/```[\s\S]*?```/g, "").trim();
  if (bodyProse) {
    root.child(div().text_size(ts.body).text_color(t.foreground).child(bodyProse));
  }

  if (action) {
    const numberedSteps = renderNumberedSteps(t, sc, "detail", item);
    if (numberedSteps) root.child(numberedSteps);
  }

  const linksRow = renderLinksRow(t, "detail", code, item.links);
  if (linksRow) root.child(linksRow);

  // Inline authenticated /media/ gallery (thumbs from the local 0600 cache; click or Space → Lightbox).
  const gallery = renderMediaGallery(v, t, item);
  if (gallery) root.child(gallery);

  // Body-only fenced blocks render once here; context code blocks render once inline inside Context below.
  const bodyCopyBlocks = renderBodyOnlyCopyBlocks(v, t, "detail", item);
  if (bodyCopyBlocks) root.child(bodyCopyBlocks);

  // Decision options stay in the body, above Context, so the choice reads with the question.
  if (!isClosedItem && decision) root.child(renderPrimitiveControls(v, t, sc, "detail", item, { inDetail: true, isParked }));

  const ctxBlocks = risk
    ? parseContextBlocks(risk.restContext)
    : (Array.isArray(item.context_blocks) && item.context_blocks.length)
      ? item.context_blocks
      : parseContextBlocks(item.context);
  const renderedCtx = renderContextBlocks(v, t, "detail-ctx", code, ctxBlocks);
  if (renderedCtx) {
    root.child(
      v_flex()
        .p(12)
        .gap(8)
        .rounded(10)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(div().text_size(ts.pill).font_semibold().text_color(t.muted).child("Context"))
        .child(renderedCtx),
    );
  }

  if (Array.isArray(item.thread) && item.thread.length > 1) {
    root.child(renderThreadTrail(v, t, sc, item));
  }

  const cta = [];
  if (!isClosedItem) {
    if (!decision) cta.push(renderPrimitiveControls(v, t, sc, "detail", item, { inDetail: true, isParked }));
    const replyBox = renderInlineReplyComposer(v, t, item);
    if (replyBox) cta.push(replyBox);
  } else {
    cta.push(renderFollowUpComposer(v, t, item));
  }
  if (item.kind !== "dump") {
    // Fix & resend: a quiet toggle at the end of the body; pinned with the CTAs while composing.
    const fix = renderFixResend(v, t, item);
    if (v.fixOpenCode === code) cta.push(fix);
    else root.child(fix);
  }

  const bodyRow = railColor
    ? h_flex()
      .id("detail-body-wrap")
      .flex_1()
      .min_h(0)
      .w_full()
      .items_stretch()
      .child(div().id("detail-rail").w(3).h_full().bg(railColor).flex_none())
      .child(root)
    : root;
  const shell = v_flex().id("detail-shell").size_full().min_h(0).child(bodyRow);
  if (cta.length) {
    shell.child(
      v_flex()
        .id("detail-cta")
        .w_full()
        .flex_none()
        .px(inset)
        .py(12)
        .gap(8)
        .border_t(1)
        .border_color(t.border)
        .bg(t.chrome || t.surface)
        .children(cta),
    );
  }
  return shell;
}

function composerField(t, input, height = 34) {
  return styledInputField(t, Input.new(input), { height });
}

function renderStashedFollowUps(v, t, code) {
  const list = v.stashedFollowUps && Object.prototype.hasOwnProperty.call(v.stashedFollowUps, code)
    ? v.stashedFollowUps[code]
    : [];
  if (!Array.isArray(list) || !list.length) return null;
  const sc = semanticColors(t);
  return v_flex()
    .id(`followup-stashed-list-${code}`)
    .w_full()
    .gap(4)
    .children(
      list.map((draft, idx) => {
        const preview = String(draft?.text || "").replace(/\s+/g, " ").trim().slice(0, 72);
        const nFiles = Array.isArray(draft?.attachments) ? draft.attachments.length : 0;
        const label = [preview || "Undone follow-up", nFiles ? `${nFiles} ${nFiles === 1 ? "file" : "files"}` : ""].filter(Boolean).join(" · ");
        return h_flex()
          .id(`followup-stashed-${code}-${idx}`)
          .w_full()
          .px(8)
          .py(4)
          .gap(8)
          .items_center()
          .justify_between()
          .rounded(8)
          .bg(t.raised)
          .border_1()
          .border_color(t.border)
          .child(div().flex_1().min_w(0).text_size(typeScale().sub).text_color(t.foreground).truncate().child(label))
          .child(
            h_flex()
              .gap(4)
              .flex_none()
              .child(
                actionButton(t, {
                  id: `followup-stashed-restore-${code}-${idx}`,
                  label: "Restore",
                  variant: "subtle",
                  activeColor: sc.decision,
                  onClick: (_e, cx) => v.restoreStashedFollowUp(code, idx, cx),
                }),
              )
              .child(
                actionButton(t, {
                  id: `followup-stashed-discard-${code}-${idx}`,
                  label: "Discard",
                  variant: "secondary",
                  onClick: (_e, cx) => v.discardStashedFollowUp(code, idx, cx),
                }),
              ),
          );
      }),
    );
}

/**
 * Follow-up composer on closed / answered cards: POST /api/dump with parent_code (12s Undo).
 */
function renderFollowUpComposer(v, t, item) {
  const open = v.followUpCode === item.code;
  const stashed = renderStashedFollowUps(v, t, item.code);
  const box = v_flex()
    .id(`detail-followup-${item.code}`)
    .p(8)
    .gap(8)
    .rounded(10)
    .bg(t.background)
    .border_1()
    .border_color(t.border);
  if (stashed) box.child(stashed);
  if (!open) {
    return box.child(
      h_flex()
        .justify_between()
        .items_center()
        .child(div().text_size(typeScale().sub).text_color(t.muted).child("Something to add?"))
        .child(
          actionButton(t, {
            id: `followup-open-${item.code}`,
            label: "Add follow-up",
            icon: "dump-plus",
            variant: "secondary",
            onClick: (_e, cx) => v.toggleFollowUp(item.code, cx),
          }),
        ),
    );
  }
  const atts = composerSet(v.followUpAttachments, item.code);
  return withDropTarget(box, v, atts)
    .child(div().text_size(typeScale().pill).font_semibold().text_color(t.muted).child(`Follow-up on ${item.code}`))
    .child(composerField(t, v.followUpInput))
    .when(Boolean(atts), (el) => el.child(renderAttachmentBar(v, t, atts, `followup-${item.code}`)))
    .child(
      h_flex()
        .justify_between()
        .gap(8)
        .child(actionButton(t, { id: `followup-cancel-${item.code}`, label: "Cancel", onClick: (_e, cx) => v.toggleFollowUp(item.code, cx) }))
        .child(
          actionButton(t, {
            id: `followup-send-${item.code}`,
            label: "Send follow-up",
            variant: "primary",
            disabled: v.busyCode === item.code || Boolean(atts?.busy),
            onClick: (_e, cx) => v.submitFollowUp(item, cx),
          }),
        ),
    );
}

/**
 * Fix & resend: flag a badly shaped card back to its team (POST /api/card/fix-resend).
 */
function renderFixResend(v, t, item) {
  const sc = semanticColors(t);
  const open = v.fixOpenCode === item.code;
  const root = v_flex().id(`detail-fix-${item.code}`).gap(8);
  root.child(
    h_flex()
      .id(`fix-toggle-${item.code}`)
      .gap(4)
      .items_center()
      .cursor_pointer()
      .on_click((_e, cx) => v.toggleFixResend(item.code, cx))
      .child(iconEl(open ? "chevron-down" : "chevron-right", 11, t.muted))
      .child(div().text_size(typeScale().sub).font_semibold().text_color(t.muted).child("Fix & resend")),
  );
  if (!open) return root;
  return root.child(
    v_flex()
      .p(8)
      .gap(8)
      .rounded(10)
      .bg(t.raised)
      .border_1()
      .border_color(t.input || t.border)
      .child(
        div()
          .text_size(typeScale().sub)
          .text_color(t.foreground)
          .child(`Send ${item.code} back to ${workspaceLabel(item.owner, v.workspaces)} + Tools to resend cleanly. Optional note:`),
      )
      .child(composerField(t, v.fixInput))
      .child(
        h_flex()
          .justify_between()
          .gap(8)
          .child(actionButton(t, { id: `fix-cancel-${item.code}`, label: "Cancel", onClick: (_e, cx) => v.toggleFixResend(item.code, cx) }))
          .child(
            actionButton(t, {
              id: `fix-send-${item.code}`,
              label: "Fix & resend",
              icon: "refresh",
              variant: "primary",
              disabled: v.busyCode === item.code,
              onClick: (_e, cx) => v.submitFixResend(item, cx),
            }),
          ),
      ),
  );
}

/** Workspace header inside Working with agents: the workspace mark and its count. */
function renderWaitingGroupHeader(v, t, group, workspaces) {
  return h_flex()
    .w_full()
    .items_center()
    .gap(8)
    .pt(2)
    .child(ownerBadge(t, group.owner, workspaces, { size: typeScale().pill, upper: true, suffix: ` · ${group.items.length}` }));
}

function renderShelfHeader(v, t, { key, title, count, badgeColor, subtitle = "" }) {
  const ts = typeScale();
  const open = Boolean(v.shelves[key]);
  return h_flex()
    .id(`shelf-toggle-${key}`)
    .w_full()
    .px(8)
    .py(8)
    .items_center()
    .justify_between()
    .rounded(6)
    .bg(t.raised)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover || t.selected || t.raised))
    .on_click((_e, cx) => v.toggleShelf(key, cx))
    .child(
      h_flex()
        .items_center()
        .gap(8)
        .child(div().text_size(ts.sub).font_semibold().text_color(t.foreground).child(`${open ? "▾" : "▸"} ${title}`))
        .child(pill(t, String(count), { fg: badgeColor, bg: tint(badgeColor, "22"), size: ts.pill })),
    )
    .when(Boolean(subtitle), (el) => el.child(div().text_size(ts.pill).text_color(t.dim || t.muted).child(subtitle)));
}

/**
 * Collapsible shelves below the active deck: My Actions, Working with agents, Snoozed.
 */
export function renderShelves(v, t, { parkedActions = [], waiting = [], snoozed = [], workspaces = [] }) {
  const sc = semanticColors(t);
  const sections = [];

  if (parkedActions.length) {
    const shelf = v_flex()
      .gap(8)
      .child(
        renderShelfHeader(v, t, {
          key: "parked",
          title: "My Actions",
          count: parkedActions.length,
          badgeColor: sc.action,
          subtitle: "Do anywhere",
        }),
      );
    if (v.shelves.parked) {
      shelf.children(
        parkedActions.map((item) => {
          const stepsLbl = actionStepsCountLabel(item);
          const hint = String(item.action_meta?.hint || "").trim();
          const metaParts = stepsLbl ? ` · ${stepsLbl}` : "";
          return h_flex()
            .id(`parked-row-${item.code}`)
            .w_full()
            .items_stretch()
            .rounded(10)
            .bg(t.background)
            .border_1()
            .border_color(t.border)
            .cursor_pointer()
            .hover((s) => s.border_color(sc.action))
            .on_click((_e, cx) => v.openDetail(item.code, cx))
            .child(div().w(3).rounded(2).bg(sc.action).flex_none())
            .child(
              h_flex()
                .flex_1()
                .min_w(0)
                .p(8)
                .gap(8)
                .items_center()
                .justify_between()
                .child(
                  v_flex()
                    .flex_1()
                    .min_w(0)
                    .gap(2)
                    .child(div().text_size(typeScale().cardTitle).font_semibold().text_color(t.foreground).truncate().child(String(item.subject || item.code)))
                    .child(
                      h_flex()
                        .gap(4)
                        .items_center()
                        .child(ownerBadge(t, item.owner, workspaces, { size: typeScale().pill, suffix: metaParts }))
                        .when(Boolean(hint), (el) => el.child(pill(t, hint, { fg: t.muted, bg: t.raised }))),
                    ),
                )
                .child(
                  actionButton(t, {
                    id: `parked-restore-${item.code}`,
                    label: "To deck",
                    variant: "secondary",
                    compact: true,
                    disabled: v.busyCode === item.code,
                    onClick: (_e, cx) => v.handleParkAction(item, false, cx),
                  }),
                ),
            );
        }),
      );
    }
    sections.push(shelf);
  }

  if (waiting.length) {
    const shelf = v_flex()
      .gap(8)
      .child(
        renderShelfHeader(v, t, {
          key: "waiting",
          title: "Working with agents",
          count: waiting.length,
          badgeColor: sc.rec,
        }),
      );
    if (v.shelves.waiting) {
      const renderWaitingRow = (w) => {
          const ack = w.waiting_ack?.status ? String(w.waiting_ack.status) : "";
          const age = relativeTime(w.waiting_since || w.resolved_at);
          const isWorking = Boolean(w.active_working_since);
          const ackAtMs = w.waiting_ack?.at ? Date.parse(w.waiting_ack.at) : 0;
          const nudgeAtMs = w.last_nudged_at ? Date.parse(w.last_nudged_at) : 0;
          const showNudged = Boolean(w.last_nudged_at) && (!ackAtMs || nudgeAtMs > ackAtMs);
          const metaBits = [
            age ? `${w.kind === "dump" ? "Sent" : "Replied"} ${age}` : "",
            isWorking ? "Working" : "",
            showNudged ? `Nudged ${relativeTime(w.last_nudged_at)}` : "",
          ].filter(Boolean);
          return v_flex()
            .id(`waiting-row-${w.code}`)
            .p(8)
            .gap(4)
            .rounded(10)
            .bg(t.background)
            .border_1()
            .border_color(t.border)
            .cursor_pointer()
            .on_click((_e, cx) => v.openDetail(w.code, cx))
            .child(
              h_flex()
                .justify_between()
                .gap(8)
                .child(div().flex_1().min_w(0).text_size(typeScale().cardTitle).font_semibold().text_color(t.foreground).truncate().child(String(w.subject || w.code)))
                .child(div().text_size(typeScale().pill).text_color(isWorking ? sc.rec : (t.dim || t.muted)).child(metaBits.join(" · "))),
            )
            .when(Boolean(ack), (el) =>
              el.child(replyCallout(t, sc, {
                id: `waiting-ack-${w.code}`,
                mark: providerMarkEl(providerMark(w.waiting_ack), t.muted),
                at: w.waiting_ack?.at ? relativeTime(w.waiting_ack.at) : "",
                body: ack,
              })),
            )
            .child(
              h_flex()
                .gap(8)
                .child(
                  actionButton(t, {
                    id: `waiting-nudge-${w.code}`,
                    label: v.nudgePending?.has(w.code) ? "Nudged" : "Nudge",
                    variant: "secondary",
                    disabled: v.busyCode === w.code || Boolean(v.nudgePending?.has(w.code)),
                    onClick: (_e, cx) => v.handleNudgeWaiting(w.code, cx),
                  }),
                )
                .child(
                  actionButton(t, {
                    id: `waiting-dismiss-${w.code}`,
                    label: "Hide",
                    variant: "secondary",
                    disabled: v.busyCode === w.code,
                    onClick: (_e, cx) => v.handleDismissWaiting(w.code, cx),
                  }),
                ),
            );
      };
      shelf.children(
        groupWaitingByOwner(waiting, { workspaces }).map((g) =>
          v_flex()
            .id(`waiting-group-${g.owner}`)
            .gap(4)
            .child(renderWaitingGroupHeader(v, t, g, workspaces))
            .children(g.items.map(renderWaitingRow)),
        ),
      );
    }
    sections.push(shelf);
  }

  if (snoozed.length) {
    const shelf = v_flex()
      .gap(8)
      .child(
        renderShelfHeader(v, t, {
          key: "snoozed",
          title: "Snoozed",
          count: snoozed.length,
          badgeColor: t.muted,
        }),
      );
    if (v.shelves.snoozed) {
      shelf.children(
        snoozed.map((s) =>
          h_flex()
            .id(`snoozed-row-${s.code}`)
            .p(8)
            .gap(8)
            .items_center()
            .justify_between()
            .rounded(10)
            .bg(t.background)
            .border_1()
            .border_color(t.border)
            .cursor_pointer()
            .on_click((_e, cx) => v.openDetail(s.code, cx))
            .child(
              v_flex()
                .flex_1()
                .min_w(0)
                .gap(2)
                .child(div().text_size(typeScale().cardTitle).font_semibold().text_color(t.foreground).truncate().child(String(s.subject || s.code)))
                .child(div().text_size(typeScale().pill).text_color(t.muted).truncate().child(`Wakes ${formatWakeTime(s.snoozed_until)}`)),
            )
            .child(
              actionButton(t, {
                id: `snoozed-wake-${s.code}`,
                label: "Wake",
                variant: "secondary",
                disabled: v.busyCode === s.code,
                onClick: (_e, cx) => v.handleUnsnooze(s, cx),
              }),
            ),
        ),
      );
    }
    sections.push(shelf);
  }

  if (!sections.length) return null;
  return v_flex().w_full().gap(12).pt(4).children(sections);
}

/**
 * First-run / 401 Setup form inside the Herdr panel (zero hardcoded secrets).
 */
export function renderSetupView(v, t) {
  const ts = typeScale();
  const sc = semanticColors(t);
  return v_flex()
    .w_full()
    .p(12)
    .gap(12)
    .rounded(10)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(div().text_size(ts.title).font_bold().text_color(t.foreground).child("Connect to Steer"))
    .child(
      div()
        .text_size(ts.body)
        .text_color(t.muted)
        .child("Enter your Steer HTTPS URL (or loopback http://127.0.0.1:8787). Tokens are saved in your OS credential store or a 0600 file — never in mod code or shared state."),
    )
    .child(
      v_flex()
        .gap(4)
        .child(div().text_size(ts.sub).font_semibold().text_color(t.foreground).child("Server URL"))
        .child(styledInputField(t, Input.new(v.setupUrlInput))),
    )
    .child(
      v_flex()
        .gap(4)
        .child(div().text_size(ts.sub).font_semibold().text_color(t.foreground).child("Bearer token"))
        .child(styledInputField(t, Input.new(v.setupTokenInput))),
    )
    .when(Boolean(v.setupError), (el) =>
      el.child(
        div()
          .p(8)
          .rounded(6)
          .bg(sc.badgeBg(sc.alertUrgent))
          .text_size(ts.sub)
          .text_color(sc.urgentInk)
          .child(v.setupError),
      ),
    )
    .child(
      h_flex()
        .gap(8)
        .flex_wrap()
        .child(
          actionButton(t, {
            id: "steer-setup-save",
            label: v.savingSetup ? "Connecting..." : "Save & connect",
            variant: "primary",
            disabled: v.savingSetup,
            onClick: (_e, cx) => v.handleSaveSetup(cx),
          }),
        )
        .child(
          actionButton(t, {
            id: "steer-setup-demo",
            label: "Connect to local --demo",
            variant: "secondary",
            disabled: v.savingSetup,
            onClick: (_e, cx) => v.handleConnectDemo(cx),
          }),
        )
        .when(Boolean(v.config?.url) && !v.config?.demo, (el) =>
          el.child(
            actionButton(t, {
              id: "steer-setup-signout",
              label: "Sign out",
              variant: "danger",
              disabled: v.savingSetup,
              onClick: (_e, cx) => v.handleSignOut(cx),
            }),
          ),
        )
        .when(Boolean(v.config), (el) =>
          el.child(
            actionButton(t, {
              id: "steer-setup-cancel",
              label: "Cancel",
              variant: "secondary",
              onClick: (_e, cx) => {
                v.showSetup = false;
                v.setupError = "";
                cx.notify();
              },
            }),
          ),
        ),
    );
}
