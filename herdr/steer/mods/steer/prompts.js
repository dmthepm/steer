// 1-click setup / fix rows (content only, zero chrome when healthy).
//
//   Empty slot  → one calm row: what it unlocks + `Ask <System> to set up` (or `Copy prompt`).
//   Warn / crit → one calm `Audit & propose fix` button (or `Copy fix prompt`).
//
// The prompt text always comes from steer_core's allowlisted registry (SETUP_PROMPTS by slug, or
// auditFixPrompt with one slug-validated id). main.js handlePromptAction sends it to the System team
// through POST /api/dump (6s Undo), or copies it while offline. Render is pure: clicks run in handlers.
// The slot's label opens Quick Dump with a setup context for a question first.

import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { SETUP_LABELS, auditAllNeedsPrompt, auditFixPrompt, needsItemName, isSetupSlug, setupPrompt } from "./steer_core.js";
import { actionButton, typeScale } from "./ui.js";

const LABEL_MAX = 16;

function shortLabel(label) {
  const s = String(label || "").trim();
  return s.length > LABEL_MAX ? `${s.slice(0, LABEL_MAX - 1)}…` : s;
}

/** The System team a prompt would go to ({ owner, label }), or null while offline (pure read). */
function promptTarget(v) {
  try {
    return typeof v?.promptTarget === "function" ? v.promptTarget() : null;
  } catch {
    return null;
  }
}

function isPromptBusy(v, key) {
  return Boolean(v?.promptBusyKeys?.has?.(key));
}

/** Button label for one prompt key: sending / sent / copied feedback, else send-or-copy. */
export function promptButtonLabel(v, key, { send, copy }) {
  if (isPromptBusy(v, key)) return "Sending…";
  if (v?.promptSentKey === key) return "Sent ✓";
  if (v?.copiedKey === `prompt:${key}`) return "Copied ✓";
  const target = v?.promptCopyKeys?.has?.(key) ? null : promptTarget(v);
  return target ? send(shortLabel(target.label)) : copy;
}

/**
 * The slot's own words. With a System team to ask they are a quiet trigger that opens Quick Dump
 * with { kind: "setup", id: slug } (a question first); the button beside it still acts in place.
 */
function setupLabel(v, t, slug, idPrefix, ts) {
  const label = div().flex_1().min_w(0).text_size(ts.sub).text_color(t.muted).truncate().child(SETUP_LABELS[slug]);
  if (!promptTarget(v) || typeof v?.openContextDump !== "function") return label;
  return h_flex()
    .id(`${idPrefix}-setup-ask`)
    .flex_1()
    .min_w(0)
    .cursor_pointer()
    .hover((st) => st.opacity(0.8))
    .on_click((_e, cx) => {
      if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
      v.openContextDump({ kind: "setup", id: slug }, { label: `${SETUP_LABELS[slug]} · none yet` });
    })
    .child(label);
}

/**
 * Empty-state setup row for a registered slug (null for anything else, so a bad slug renders
 * nothing rather than a broken button).
 */
export function renderSetupRow(v, t, slug, idPrefix) {
  if (!isSetupSlug(slug) || !setupPrompt(slug)) return null;
  const ts = typeScale();
  const key = `setup:${slug}`;
  return h_flex()
    .id(`${idPrefix}-setup`)
    .w_full()
    .min_w(0)
    .gap(8)
    .items_center()
    .child(setupLabel(v, t, slug, idPrefix, ts))
    .child(
      h_flex().flex_none().max_w(240).child(actionButton(t, {
        id: `${idPrefix}-setup-btn`,
        label: promptButtonLabel(v, key, { send: (lbl) => `Ask ${lbl} to set up`, copy: "Copy prompt" }),
        icon: promptTarget(v) ? "terminal" : "copy",
        variant: "secondary",
        disabled: isPromptBusy(v, key),
        onClick: (_e, cx) => v.handlePromptAction({ kind: "setup", id: slug }, cx),
      })),
    );
}

/** An empty slot with its quiet line and, when the slug is registered, the setup row under it. */
export function renderSetupEmpty(v, t, { id, text, slug }) {
  const ts = typeScale();
  const row = renderSetupRow(v, t, slug, id);
  return v_flex()
    .id(id)
    .w_full()
    .gap(8)
    .child(div().text_size(ts.body).text_color(t.muted).child(text))
    .when(Boolean(row), (el) => el.child(row));
}

/**
 * `Audit & propose fix` for a warn / crit thing: an allowlisted scope plus a slug-validated id.
 * Returns null when the id does not validate (nothing is ever sent for it).
 */
export function renderAuditButton(v, t, scope, rawId, elId, { label = "Audit & propose fix", ids = [] } = {}) {
  const id = typeof rawId === "string" ? rawId : "";
  if (!(scope === "needs" && id === "all" ? auditAllNeedsPrompt(ids) : auditFixPrompt(scope, id))) return null;
  if (scope === "needs" && label === "Audit & propose fix") label = `Audit ${needsItemName(id)}`;
  const key = `${scope}:${id}`;
  return h_flex().id(`${elId}-audit`).min_w(0).child(actionButton(t, {
    id: `${elId}-audit-btn`,
    label: promptButtonLabel(v, key, { send: () => label, copy: scope === "needs" ? "Copy audit prompt" : "Copy fix prompt" }),
    variant: "subtle",
    disabled: isPromptBusy(v, key),
    onClick: (_e, cx) => v.handlePromptAction({ kind: scope, id }, cx),
  }));
}
