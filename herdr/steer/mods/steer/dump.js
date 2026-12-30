// Quick Dump composer (role: "dump" dialog, opened from `+ Dump` or the palette).
// Workspace quick-tag pills (default: the active Herdr space when it names a workspace),
// multi-line text with localStorage draft persistence, pasted URLs pulled into removable
// link chips (steer_core.extractDumpLinks), file attachments (Attach button or drop; see
// attachments.js), Cmd/Ctrl+Enter submit, and a 12s Undo. Attachments clear only when the
// server accepts the dump; an Undo puts text, links and attachments back.
//
// Tap anything: opened with a context ({ kind, id } from a Live tile, Needs you line, empty slot,
// stuck message or the Card Detail `>_`), the composer shows one "↳ <context>" line (× drops it,
// the typed text stays), up to three steer_core contextStarters chips, and keeps its draft per
// context. Plain chips send their registry prompt with context_ref and the 12s Undo; "…" chips only
// fill the input. Every send carries context_ref and needs an explicit workspace.
//
// Refine… (a review's Undo bar, after its undo): the same dialog on a card with review_intent, showing
// "↳ CODE · 2nd opinion" and Claude | Codex | Gemini | All 3 in place of starters (the default outlined).
// A chip, or Ctrl/⌘+Enter for the default, posts /api/decide steer with intent + target_provider and the
// typed text as an optional note; the server writes the review instructions.

import { div } from "gpui-kit";
import * as base from "gpui-base";
import { focused, spaces } from "herdr";
import { AttachmentSet, renderAttachmentBar, withDropTarget } from "./attachments.js";
import {
  cleanContextRef,
  contextDraftKey,
  contextRefLabel,
  contextStarters,
  extractDumpLinks,
  normalizeTileAction,
  REVIEW_INTENTS,
  REVIEW_PROVIDERS,
  intentUndoSummary,
  planComposerPrefill,
  reviewProviderChips,
  reviewProviderLabel,
  systemOwnerId,
  defaultComposerOwner,
  explicitPrefixOwner,
  resolveComposerSubmitOwner,
} from "./steer_core.js";
import { UNDO_WINDOW_SECONDS, makeUndoEntry } from "./undo.js";
import { actionButton, iconEl, linkMarkEl, pill, providerMarkEl, styledInputField, tint, typeScale, workspaceLabel } from "./ui.js";

export const DUMP_DRAFT_KEY = "steer:dump-draft";
export const HELD_DRAFT_MSG = "Held: looks like a pasted secret — draft kept (edit & resend, or send secrets directly).";
const URL_FOLLOWED_BY_SPACE_RE = /https?:\/\/\S+\s/i;
const TEXT_OWNER_PREFIX_RE = /^\s*[a-z0-9][a-z0-9_-]{0,31}\s*:/i;

const CONTEXT_LABEL_MAX = 80;
const CONTEXT_LEVELS = ["ok", "warn", "crit"];
const OWNER_ID_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;

function readDraft(key = DUMP_DRAFT_KEY) {
  try {
    return typeof localStorage === "undefined" ? "" : String(localStorage.getItem(key) || "");
  } catch {
    return "";
  }
}

function writeDraft(text, key = DUMP_DRAFT_KEY) {
  try {
    if (typeof localStorage === "undefined") return;
    if (text) localStorage.setItem(key, text);
    else localStorage.removeItem(key);
  } catch {
    // Storage is a convenience only.
  }
}

/** Where a context's draft lives: its own key per kind:id, so two contexts never share text. */
export function contextDraftStorageKey(ref) {
  const k = contextDraftKey(ref);
  return k ? `${DUMP_DRAFT_KEY}:${k}` : DUMP_DRAFT_KEY;
}

/**
 * Validated dialog context from overlay props ({ context_kind, context_id, context_label,
 * context_level, owner }), else null. Only strings that pass steer_core's registry survive.
 */
export function dumpContextFromProps(props) {
  const p = props && typeof props === "object" ? props : {};
  const ref = cleanContextRef({ kind: p.context_kind, id: p.context_id });
  if (!ref) return null;
  const label = String(p.context_label || "").replace(/\s+/g, " ").trim().slice(0, CONTEXT_LABEL_MAX) || contextRefLabel(ref);
  const level = CONTEXT_LEVELS.includes(p.context_level) ? p.context_level : "ok";
  const owner = OWNER_ID_RE.test(String(p.owner || "")) ? String(p.owner) : "";
  const intent = String(p.review_intent || "");
  const review = ref.kind === "card" && REVIEW_INTENTS.includes(intent)
    ? { intent, provider: REVIEW_PROVIDERS.includes(p.review_provider) ? p.review_provider : "claude" }
    : null;
  return review ? { ref, label, level, owner, review } : { ref, label, level, owner };
}

/** Multi-line text state when this Herdr build has TextareaState, else a single-line InputState. */
export function newTextArea(opts) {
  if (base.TextareaState && typeof base.TextareaState.new === "function") {
    return { state: base.TextareaState.new(opts), multi: true };
  }
  return { state: base.InputState.new(opts), multi: false };
}

export function textAreaElement(ta) {
  const comp = ta.multi && base.Textarea && typeof base.Textarea.new === "function" ? base.Textarea : base.Input;
  return comp.new(ta.state);
}

/** The workspace id matching the active Herdr space name (its id, label or any alias), else "". */
export function defaultDumpOwner(workspaces = []) {
  let name = "";
  try {
    const f = focused();
    const sp = f?.space;
    if (sp && typeof sp === "object") name = String(sp.name || "");
    else if (sp) name = String((spaces() || []).find((s) => s && s.id === sp)?.name || "");
  } catch {
    name = "";
  }
  const key = name.trim().toLowerCase();
  if (!key) return "";
  const hit = (Array.isArray(workspaces) ? workspaces : []).find((w) => {
    const id = String(w?.id || "").toLowerCase();
    const aliases = Array.isArray(w?.aliases) ? w.aliases.map((a) => String(a || "").toLowerCase()) : [];
    return id && (id === key || String(w?.label || "").toLowerCase() === key || aliases.includes(key));
  });
  return hit ? String(hit.id) : "";
}

export function isSubmitChord(e) {
  const key = String(e?.key ?? e?.keystroke?.key ?? "").toLowerCase();
  const mods = e?.modifiers ?? e?.keystroke?.modifiers ?? {};
  return key === "enter" && Boolean(mods.platform || mods.control || mods.meta || mods.ctrl);
}

export class DumpComposer {
  /** `context` is dumpContextFromProps(...) (or null for a plain Quick Dump). */
  constructor(context = null) {
    this.authFailed = false;
    this.context = context && context.ref ? context : null;
    this.draftKey = this.context ? contextDraftStorageKey(this.context.ref) : DUMP_DRAFT_KEY;
    const review = this.context?.review;
    const placeholder = review
      ? `Add a note (optional)… (Ctrl/⌘+Enter sends to ${reviewProviderLabel(review.provider)})`
      : (this.context ? "Ask about this… (Ctrl/⌘+Enter to send)" : "Dump a thought… (Ctrl/⌘+Enter to send)");
    this.text = newTextArea({ value: readDraft(this.draftKey), placeholder });
    this.owner = this.context?.owner || "";
    this.ownerTouched = Boolean(this.owner);
    this._defaulted = false;
    this.starterBusy = new Set();
    this.links = [];
    this.busy = false;
    this.error = "";
    this.sentLabel = "";
    this.lastSavedDraft = this.text.state.value();
    this.attachments = new AttachmentSet();
    this.pendingPrefill = null;
  }

  value() {
    return String(this.text.state.value() || "");
  }

  /** Default the workspace pill once from the active Herdr space; the operator can toggle it off. */
  ensureDefaultOwner(workspaces) {
    if (this.context) {
      // A context always goes to a known team: the one it was opened for, else System (or the only one).
      const ws = Array.isArray(workspaces) ? workspaces : [];
      const ids = ws.map((w) => String(w?.id || "")).filter(Boolean);
      if (!this.owner || (ids.length && !ids.includes(this.owner))) {
        this.owner = systemOwnerId(ws) || (ids.length === 1 ? ids[0] : "");
        this.ownerTouched = true;
      }
      return;
    }
    if (this.ownerTouched || this.owner || this._defaulted) return;
    this.owner = defaultComposerOwner(workspaces, defaultDumpOwner(workspaces));
    this._defaulted = true;
  }

  /** The starter chips for this context ([] without one, or for a card). */
  starters() {
    const c = this.context;
    return c && !c.review ? contextStarters(c.ref.kind, c.ref.id, c.level) : [];
  }

  /** Refine…: Claude | Codex | Gemini | All 3 for a review context ([] otherwise). */
  reviewChips() {
    return this.context?.review ? reviewProviderChips(this.context.review.provider) : [];
  }

  /**
   * Send the review to `provider` (a family or "all") with the typed text as an optional note. Resolves the
   * decision undo entry (with Refine…) or null. One in flight; a hold keeps the note.
   */
  async sendReview(provider, api, workspaces) {
    const rv = this.context?.review;
    if (!rv || !api || this.busy || !["all", ...REVIEW_PROVIDERS].includes(provider)) return null;
    this.sync();
    const note = this.value().trim();
    const code = this.context.ref.id;
    this.busy = true;
    this.error = "";
    try {
      const res = await api.decide({ code, decision: "steer", note, intent: rv.intent, targetProvider: provider });
      if (res && res.status === "held") {
        this.error = HELD_DRAFT_MSG;
        return null;
      }
      this.clear();
      const team = this.owner ? workspaceLabel(this.owner, workspaces) : "";
      this.sentLabel = intentUndoSummary(rv.intent, { provider, team });
      return makeUndoEntry("decision", {
        code,
        decisionId: res?.decision_id || res?.item?.decision_id || "",
        label: this.sentLabel,
        intent: rv.intent,
        review: { intent: rv.intent, provider },
        owner: this.owner,
        note,
      });
    } catch (err) {
      this.error = err?.status === 409 ? "This card already moved on." : (err?.message || "Could not send.");
      this.authFailed = Boolean(err?.isAuth);
      return null;
    } finally {
      this.busy = false;
    }
  }

  /** ×: drop the context and keep the typed text (it moves back to the plain Quick Dump draft). */
  clearContext() {
    if (!this.context) return;
    const text = this.value();
    writeDraft("", this.draftKey);
    this.context = null;
    this.draftKey = DUMP_DRAFT_KEY;
    writeDraft(text, this.draftKey);
    this.lastSavedDraft = text;
  }

  /**
   * Run starter chip `i`. A "…" chip fills the input (returns { filled: true }); a plain chip POSTs
   * its registry prompt with context_ref and resolves an undo entry (or null). Per-chip in-flight
   * key, released the moment the POST settles.
   */
  async runStarter(i, api, workspaces) {
    const chip = this.starters()[i];
    if (!chip || !this.context) return null;
    if (chip.fill) {
      const cur = this.value();
      this.text.state.set_value(cur.trim() ? `${cur.replace(/\s*$/, " ")}${chip.fill}` : chip.fill);
      this.sync();
      this.text.state.focus?.();
      return { filled: true };
    }
    const key = `${this.context.ref.kind}:${this.context.ref.id}:${i}`;
    if (!api || this.starterBusy.has(key)) return null;
    if (!this.owner) {
      this.error = "Pick a workspace above first.";
      return null;
    }
    this.starterBusy.add(key);
    this.error = "";
    try {
      const res = await api.dump({ text: chip.send, owner: this.owner, contextRef: this.context.ref });
      if (res && res.status === "held") {
        this.error = HELD_DRAFT_MSG;
        return null;
      }
      this.sentLabel = `Asked ${workspaceLabel(this.owner, workspaces)}`;
      return makeUndoEntry("dump", { codes: res?.undo_codes, undoToken: res?.undo_token, label: this.sentLabel });
    } catch (err) {
      this.error = err?.message || "Could not send.";
      this.authFailed = Boolean(err?.isAuth);
      return null;
    } finally {
      this.starterBusy.delete(key);
    }
  }

  /**
   * HS231: seed the composer from a routine tile safely. Same-owner merge only; refuses to merge
   * or retarget when a draft/attachment exists for a different or unset owner, or when workspaces
   * are known and the target owner is not in them.
   */
  applyPrefill(owner, prefill, workspaces = []) {
    const validOwners = Array.isArray(workspaces)
      ? workspaces.map((w) => w && w.id).filter(Boolean)
      : [];
    const hasAttachments = Boolean((this.attachments?.files?.length || 0) > 0 || this.links.length > 0);
    const plan = planComposerPrefill({
      currentText: this.value(),
      currentOwner: this.owner,
      hasAttachments,
      targetOwner: owner,
      prefill,
      validOwners,
    });
    if (!plan.ok) {
      if (plan.reason === "draft-conflict") {
        this.ownerTouched = true;
        this.error = "Finish or clear your saved draft before steering another workspace's routine.";
      } else if (plan.reason === "unknown-owner") {
        this.ownerTouched = true;
        this.error = "Unknown workspace for this routine.";
      }
      return false;
    }
    this.text.state.set_value(plan.text);
    this.owner = plan.owner;
    this.ownerTouched = true;
    this.error = "";
    writeDraft(plan.text, this.draftKey);
    this.lastSavedDraft = plan.text;
    return true;
  }

  /** Queue a boot-time routine prefill until workspaces load so unknown owners are rejected. */
  queuePrefill(owner, prefill) {
    const act = normalizeTileAction({ kind: "steer", owner, prefill });
    if (!act) return false;
    const hasDraft = Boolean(this.value().trim()) || Boolean((this.attachments?.files?.length || 0) > 0 || this.links.length > 0);
    const curOwn = typeof this.owner === "string" ? this.owner : "";
    if (hasDraft && (!curOwn || curOwn !== act.owner)) {
      this.ownerTouched = true;
      this.error = "Finish or clear your saved draft before steering another workspace's routine.";
      return false;
    }
    this.pendingPrefill = { owner: act.owner, prefill: act.prefill };
    return true;
  }

  /** Resolve a queued boot-time prefill once workspace config has loaded. */
  applyPendingPrefill(workspaces) {
    if (!this.pendingPrefill) return false;
    const { owner, prefill } = this.pendingPrefill;
    this.pendingPrefill = null;
    return this.applyPrefill(owner, prefill, workspaces);
  }

  toggleOwner(id) {
    this.sync();
    this.ownerTouched = true;
    this._defaulted = true;
    this.owner = this.owner === id ? "" : id;
  }

  removeLink(url) {
    this.links = this.links.filter((u) => u !== url);
  }

  /**
   * Persist the draft and pull finished pasted URLs (followed by whitespace) into chips.
   * Call from event handlers only (key, click, submit, close) — never from render().
   * Returns true when visible state changed.
   */
  sync() {
    let changed = false;
    const raw = this.value();
    if (URL_FOLLOWED_BY_SPACE_RE.test(raw)) {
      const out = extractDumpLinks(raw, this.links);
      this.links = out.links;
      this.text.state.set_value(out.text);
      changed = true;
    }
    const now = this.value();
    if (now !== this.lastSavedDraft) {
      writeDraft(now, this.draftKey);
      this.lastSavedDraft = now;
    }
    return changed;
  }

  /** Final payload: every URL becomes a chip; returns null when there is nothing to send. */
  buildPayload() {
    const out = extractDumpLinks(this.value(), this.links);
    const files = this.attachments.files;
    if (!out.text && !out.links.length && !files.length) return null;
    // Attachment-only sends get the PWA's fallback body ("Attached shot.png, notes.md").
    const fallback = files.length
      ? `Attached ${files.map((f) => f.name).join(", ")}`
      : `Attached ${out.links.length === 1 ? "link" : `${out.links.length} links`}`;
    return {
      text: out.text || fallback,
      owner: this.owner,
      links: out.links,
      attachments: this.attachments.payload(),
      draft: {
        text: this.value(),
        owner: this.owner,
        ownerTouched: Boolean(this.ownerTouched),
        links: this.links.slice(),
        attachments: this.attachments.snapshot(),
      },
    };
  }

  clear() {
    this.text.state.set_value("");
    this.links = [];
    this.attachments.clear();
    writeDraft("", this.draftKey);
    this.lastSavedDraft = "";
  }

  restore(draft) {
    if (!draft) return;
    this.text.state.set_value(String(draft.text || ""));
    this.owner = String(draft.owner || "");
    this.ownerTouched = draft.ownerTouched !== undefined ? Boolean(draft.ownerTouched) : true;
    this.links = Array.isArray(draft.links) ? draft.links.slice() : [];
    this.attachments.restore(draft.attachments);
    this.sentLabel = "";
    writeDraft(this.value(), this.draftKey);
    this.lastSavedDraft = this.value();
  }

  /** POST /api/dump with a 12s undo window. Resolves the undo entry (or null). */
  async submit(api, workspaces) {
    if (this.context?.review) return this.sendReview(this.context.review.provider, api, workspaces);
    this.sync();
    const payload = this.buildPayload();
    this.authFailed = false;
    if (!payload || this.busy || !api || this.attachments.busy) return null;
    const typedOwner = explicitPrefixOwner(payload.text, workspaces);
    const submitOwner = resolveComposerSubmitOwner({
      text: payload.text,
      selectedOwner: payload.owner,
      ownerUserSet: Boolean(this.ownerTouched),
      workspaces,
    });
    // Same rule as the PWA: files go to one explicitly chosen workspace, never auto-routed.
    if (payload.attachments.length && !submitOwner && !typedOwner && !TEXT_OWNER_PREFIX_RE.test(payload.text)) {
      this.error = "Pick a workspace above before sending attachments.";
      return null;
    }
    if (this.context && !submitOwner) {
      this.error = "Pick a workspace above to send this.";
      return null;
    }
    this.busy = true;
    this.error = "";
    try {
      const res = await api.dump({
        text: payload.text,
        owner: submitOwner,
        links: payload.links,
        attachments: payload.attachments,
        contextRef: this.context ? this.context.ref : null,
      });
      // HS267: credential-filter hold must preserve the typed draft, links, and attachments.
      if (res && res.status === "held") {
        this.error = HELD_DRAFT_MSG;
        return null;
      }
      this.clear();
      if (!this.context) {
        this.owner = "";
        this.ownerTouched = false;
        this._defaulted = false;
        this.ensureDefaultOwner(workspaces);
      }
      const displayOwner = submitOwner || typedOwner;
      const who = displayOwner ? workspaceLabel(displayOwner, workspaces) : "auto-routing";
      this.sentLabel = `Thought sent · ${who}`;
      return makeUndoEntry("dump", {
        codes: res?.undo_codes,
        undoToken: res?.undo_token,
        label: this.sentLabel,
        draft: payload.draft,
      });
    } catch (err) {
      this.error = err?.message || "Could not send thought.";
      // A 401/403 means this server's token is no longer good: the caller purges its media cache.
      this.authFailed = Boolean(err?.isAuth);
      return null;
    } finally {
      this.busy = false;
    }
  }
}

/**
 * Render the Quick Dump composer. `v.dumpComposer` holds state; `v.submitDump(cx)` sends.
 */
export function renderDumpView(v, t) {
  // Pure: reads composer state only. Draft persistence and URL chips run in sync(), from handlers.
  const ts = typeScale();
  const dc = v.dumpComposer;
  const ws = Array.isArray(v.workspaces) ? v.workspaces : [];

  const pills = h_flexWrap()
    .children(
      ws.map((w) => {
        const id = String(w?.id || "");
        const active = dc.owner === id;
        return base.h_flex()
          .id(`dump-owner-${id}`)
          .px(8)
          .py(3)
          .rounded(99)
          .bg(active ? tint(t.accent, "24") : t.raised)
          .border_1()
          .border_color(active ? t.accent : t.border)
          .cursor_pointer()
          .on_click((_e, cx) => {
            dc.toggleOwner(id);
            cx.notify();
          })
          .child(div().text_size(ts.pill).font_semibold().text_color(active ? t.accent : t.muted).child(workspaceLabel(id, ws)));
      }),
    );

  const body = base.v_flex()
    .id("steer-dump-body")
    .flex_1()
    .min_h(0)
    .w_full()
    .gap(8)
    .overflow_y_scroll()
    .child(
      base.h_flex()
        .items_center()
        .justify_between()
        .child(div().text_size(ts.heading).font_semibold().text_color(t.foreground).child(dc.context?.review ? "Refine" : (dc.context ? "Ask" : "Quick Dump")))
        .child(div().text_size(ts.pill).text_color(t.dim || t.muted).child(dc.owner ? `→ ${workspaceLabel(dc.owner, ws)}` : (dc.context ? "Pick a workspace" : "Auto-route"))),
    )
    .child(pills);

  if (dc.context) {
    const chips = dc.starters();
    body.child(
      base.h_flex()
        .id("dump-ctx")
        .w_full()
        .min_w(0)
        .gap(6)
        .items_center()
        .child(div().flex_none().text_size(ts.sub).text_color(t.muted).child("↳"))
        .child(div().id("dump-ctx-label").min_w(0).text_size(ts.sub).font_semibold().text_color(t.foreground).truncate().child(dc.context.label))
        .child(
          base.h_flex()
            .id("dump-ctx-x")
            .flex_none()
            .size(22)
            .items_center()
            .justify_center()
            .rounded(99)
            .cursor_pointer()
            .hover((st) => st.bg(t.raised))
            .on_click((_e, cx) => {
              if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
              dc.clearContext();
              cx.notify();
            })
            .child(iconEl("x", 10, t.muted)),
        ),
    );
    const reviewChips = dc.reviewChips();
    if (reviewChips.length) {
      body.child(
        h_flexWrap().id("dump-review-chips").children(
          reviewChips.map((chip) =>
            base.h_flex()
              .id(`dump-review-${chip.provider}`)
              .gap(4)
              .items_center()
              .px(9)
              .py(4)
              .rounded(99)
              .bg(t.raised)
              .border_1()
              // The default (what Ctrl/⌘+Enter sends to) is outlined; All 3 is the 3-way shootout.
              .border_color(chip.isDefault ? t.muted : t.border)
              .cursor_pointer()
              .hover((st) => st.bg(t.hover || t.raised))
              .on_click((_e, cx) => v.sendDumpReview(chip.provider, cx))
              .children([providerMarkEl(chip.mark ? { key: chip.mark } : null, t.muted)].filter(Boolean))
              .child(div().text_size(ts.pill).font_semibold().text_color(t.foreground).child(chip.label)),
          ),
        ),
      );
    }
    if (chips.length) {
      body.child(
        h_flexWrap().id("dump-ctx-starters").children(
          chips.map((chip, i) =>
            base.h_flex()
              .id(`dump-ctx-starter-${i}`)
              .px(9)
              .py(4)
              .rounded(99)
              .bg(t.raised)
              .border_1()
              .border_color(t.border)
              .cursor_pointer()
              .hover((st) => st.bg(t.hover || t.raised))
              .on_click((_e, cx) => v.runDumpStarter(i, cx))
              .child(div().text_size(ts.pill).font_semibold().text_color(chip.fill ? t.muted : t.foreground).child(chip.label)),
          ),
        ),
      );
    }
  }

  body.child(styledInputField(t, textAreaElement(dc.text), { multi: dc.text.multi, minH: 96, height: 34 }));

  if (dc.links.length) {
    body.child(
      h_flexWrap().children(
        dc.links.map((url, idx) =>
          base.h_flex()
            .id(`dump-link-${idx}`)
            .gap(4)
            .items_center()
            .px(7)
            .py(2)
            .rounded(6)
            .bg(t.raised)
            .border_1()
            .border_color(t.border)
            .children([linkMarkEl(url, t.accent)].filter(Boolean))
            .child(div().text_size(ts.sub).text_color(t.accent).truncate().child(url.replace(/^https?:\/\//i, "").slice(0, 40)))
            .child(
              base.h_flex()
                .id(`dump-link-rm-${idx}`)
                .cursor_pointer()
                .on_click((_e, cx) => {
                  dc.removeLink(url);
                  cx.notify();
                })
                .child(iconEl("x", 10, t.muted)),
            ),
        ),
      ),
    );
  }

  body.child(renderAttachmentBar(v, t, dc.attachments, "dump"));

  if (dc.error) {
    body.child(pill(t, dc.error, { fg: t.blocked || t.accent }));
  }

  const footer = base.h_flex()
    .id("steer-dump-footer")
    .flex_none()
    .justify_between()
    .items_center()
    .gap(6)
    .child(div().text_size(ts.pill).text_color(t.dim || t.muted).child(dc.sentLabel || `Ctrl/⌘+Enter to send · ${UNDO_WINDOW_SECONDS}s undo`))
    .child(
      actionButton(t, {
        id: "dump-send",
        label: dc.busy ? "Sending…" : (dc.context?.review ? `Send to ${reviewProviderLabel(dc.context.review.provider)}` : "Send thought"),
        icon: "dump-plus",
        variant: "primary",
        disabled: dc.busy,
        onClick: (_e, cx) => v.submitDump(cx),
      }),
    );

  return withDropTarget(base.v_flex().id("steer-dump"), v, dc.attachments)
    .size_full()
    .min_h(0)
    .gap(8)
    .child(body)
    .child(footer);
}

function h_flexWrap() {
  return base.h_flex().flex_wrap().gap(5);
}
