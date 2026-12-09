// Quick Dump composer (role: "dump" dialog, opened from `+ Dump` or the palette).
// Workspace quick-tag pills (default: the active Herdr space when it names a workspace),
// multi-line text with localStorage draft persistence, pasted URLs pulled into removable
// link chips (steer_core.extractDumpLinks), file attachments (Attach button or drop; see
// attachments.js), Cmd/Ctrl+Enter submit, and a 6s Undo. Attachments clear only when the
// server accepts the dump; an Undo puts text, links and attachments back.

import { div } from "gpui-kit";
import * as base from "gpui-base";
import { focused, spaces } from "herdr";
import { AttachmentSet, renderAttachmentBar, withDropTarget } from "./attachments.js";
import { extractDumpLinks, normalizeTileAction, planComposerPrefill } from "./steer_core.js";
import { makeUndoEntry } from "./undo.js";
import { actionButton, iconEl, pill, styledInputField, tint, typeScale, workspaceLabel } from "./ui.js";

export const DUMP_DRAFT_KEY = "steer:dump-draft";
export const HELD_DRAFT_MSG = "Held: looks like a pasted secret — draft kept (edit & resend, or send secrets directly).";
const URL_FOLLOWED_BY_SPACE_RE = /https?:\/\/\S+\s/i;
const TEXT_OWNER_PREFIX_RE = /^\s*[a-z0-9][a-z0-9_-]{0,31}\s*:/i;

function readDraft() {
  try {
    return typeof localStorage === "undefined" ? "" : String(localStorage.getItem(DUMP_DRAFT_KEY) || "");
  } catch {
    return "";
  }
}

function writeDraft(text) {
  try {
    if (typeof localStorage === "undefined") return;
    if (text) localStorage.setItem(DUMP_DRAFT_KEY, text);
    else localStorage.removeItem(DUMP_DRAFT_KEY);
  } catch {
    // Storage is a convenience only.
  }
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
  constructor() {
    this.authFailed = false;
    this.text = newTextArea({ value: readDraft(), placeholder: "Dump a thought… (Ctrl/⌘+Enter to send)" });
    this.owner = "";
    this.ownerTouched = false;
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
    if (this.ownerTouched || this.owner) return;
    this.owner = defaultDumpOwner(workspaces);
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
    writeDraft(plan.text);
    this.lastSavedDraft = plan.text;
    return true;
  }

  /** Queue a boot-time routine prefill until workspaces load so unknown owners are rejected. */
  queuePrefill(owner, prefill) {
    const act = normalizeTileAction({ kind: "steer", owner, prefill });
    if (!act) return false;
    const hasDraft = Boolean(this.value().trim()) || Boolean((this.attachments?.files?.length || 0) > 0 || this.links.length > 0);
    const curOwn = typeof this.owner === "string" ? this.owner.trim().toLowerCase() : "";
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
      writeDraft(now);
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
      draft: { text: this.value(), owner: this.owner, links: this.links.slice(), attachments: this.attachments.snapshot() },
    };
  }

  clear() {
    this.text.state.set_value("");
    this.links = [];
    this.attachments.clear();
    writeDraft("");
    this.lastSavedDraft = "";
  }

  restore(draft) {
    if (!draft) return;
    this.text.state.set_value(String(draft.text || ""));
    this.owner = String(draft.owner || "");
    this.ownerTouched = true;
    this.links = Array.isArray(draft.links) ? draft.links.slice() : [];
    this.attachments.restore(draft.attachments);
    this.sentLabel = "";
    writeDraft(this.value());
    this.lastSavedDraft = this.value();
  }

  /** POST /api/dump with a 6s undo window. Resolves the undo entry (or null). */
  async submit(api, workspaces) {
    this.sync();
    const payload = this.buildPayload();
    this.authFailed = false;
    if (!payload || this.busy || !api || this.attachments.busy) return null;
    // Same rule as the PWA: files go to one explicitly chosen workspace, never auto-routed.
    if (payload.attachments.length && !payload.owner && !TEXT_OWNER_PREFIX_RE.test(payload.text)) {
      this.error = "Pick a workspace above before sending attachments.";
      return null;
    }
    this.busy = true;
    this.error = "";
    try {
      const res = await api.dump({
        text: payload.text,
        owner: payload.owner,
        links: payload.links,
        attachments: payload.attachments,
        delaySeconds: 6,
      });
      // HS267: credential-filter hold must preserve the typed draft, links, and attachments.
      if (res && res.status === "held") {
        this.error = HELD_DRAFT_MSG;
        return null;
      }
      this.clear();
      const who = payload.owner ? workspaceLabel(payload.owner, workspaces) : "auto-routing";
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

  const root = withDropTarget(base.v_flex().id("steer-dump"), v, dc.attachments)
    .w_full()
    .gap(8)
    .child(
      base.h_flex()
        .items_center()
        .justify_between()
        .child(div().text_size(ts.heading).font_semibold().text_color(t.foreground).child("Quick Dump"))
        .child(div().text_size(ts.pill).text_color(t.dim || t.muted).child(dc.owner ? `→ ${workspaceLabel(dc.owner, ws)}` : "Auto-route")),
    )
    .child(pills)
    .child(styledInputField(t, textAreaElement(dc.text), { multi: dc.text.multi, minH: 96, height: 34 }));

  if (dc.links.length) {
    root.child(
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

  root.child(renderAttachmentBar(v, t, dc.attachments, "dump"));

  if (dc.error) {
    root.child(pill(t, dc.error, { fg: t.blocked || t.accent }));
  }

  return root.child(
    base.h_flex()
      .justify_between()
      .items_center()
      .gap(6)
      .child(div().text_size(ts.pill).text_color(t.dim || t.muted).child(dc.sentLabel || "Ctrl/⌘+Enter to send · 6s undo"))
      .child(
        actionButton(t, {
          id: "dump-send",
          label: dc.busy ? "Sending…" : "Send thought",
          icon: "dump-plus",
          variant: "primary",
          disabled: dc.busy,
          onClick: (_e, cx) => v.submitDump(cx),
        }),
      ),
  );
}

function h_flexWrap() {
  return base.h_flex().flex_wrap().gap(5);
}
