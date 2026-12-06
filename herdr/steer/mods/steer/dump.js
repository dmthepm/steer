// Quick Dump composer (role: "dump" dialog, opened from `+ Dump` or the palette).
// Workspace quick-tag pills (default: the active Herdr space when it names a workspace),
// multi-line text with localStorage draft persistence, pasted URLs pulled into removable
// link chips (steer_core.extractDumpLinks), Cmd/Ctrl+Enter submit, and a 6s Undo.

import { div } from "gpui-kit";
import * as base from "gpui-base";
import { focused, spaces } from "herdr";
import { extractDumpLinks } from "./steer_core.js";
import { makeUndoEntry } from "./undo.js";
import { actionButton, iconEl, pill, tint, workspaceLabel } from "./ui.js";

export const DUMP_DRAFT_KEY = "steer:dump-draft";
const URL_FOLLOWED_BY_SPACE_RE = /https?:\/\/\S+\s/i;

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

/** The workspace id matching the active Herdr space name (or label), else "". */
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
    return id && (id === key || String(w?.label || "").toLowerCase() === key);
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
    this.text = newTextArea({ value: readDraft(), placeholder: "Dump a thought… (Ctrl/⌘+Enter to send)" });
    this.owner = "";
    this.ownerTouched = false;
    this.links = [];
    this.busy = false;
    this.error = "";
    this.sentLabel = "";
    this.lastSavedDraft = this.text.state.value();
  }

  value() {
    return String(this.text.state.value() || "");
  }

  /** Default the workspace pill once from the active Herdr space; the operator can toggle it off. */
  ensureDefaultOwner(workspaces) {
    if (this.ownerTouched || this.owner) return;
    this.owner = defaultDumpOwner(workspaces);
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
    if (!out.text && !out.links.length) return null;
    return {
      text: out.text || `Attached ${out.links.length === 1 ? "link" : `${out.links.length} links`}`,
      owner: this.owner,
      links: out.links,
      draft: { text: this.value(), owner: this.owner, links: this.links.slice() },
    };
  }

  clear() {
    this.text.state.set_value("");
    this.links = [];
    writeDraft("");
    this.lastSavedDraft = "";
  }

  restore(draft) {
    if (!draft) return;
    this.text.state.set_value(String(draft.text || ""));
    this.owner = String(draft.owner || "");
    this.ownerTouched = true;
    this.links = Array.isArray(draft.links) ? draft.links.slice() : [];
    this.sentLabel = "";
    writeDraft(this.value());
    this.lastSavedDraft = this.value();
  }

  /** POST /api/dump with a 6s undo window. Resolves the undo entry (or null). */
  async submit(api, workspaces) {
    this.sync();
    const payload = this.buildPayload();
    if (!payload || this.busy || !api) return null;
    this.busy = true;
    this.error = "";
    try {
      const res = await api.dump({ text: payload.text, owner: payload.owner, links: payload.links, delaySeconds: 6 });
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
          .child(div().text_size(11).font_semibold().text_color(active ? t.accent : t.muted).child(workspaceLabel(id, ws)));
      }),
    );

  const root = base.v_flex()
    .id("steer-dump")
    .w_full()
    .gap(8)
    .child(
      base.h_flex()
        .items_center()
        .justify_between()
        .child(div().text_size(13).font_semibold().text_color(t.foreground).child("Quick Dump"))
        .child(div().text_size(10.5).text_color(t.dim || t.muted).child(dc.owner ? `→ ${workspaceLabel(dc.owner, ws)}` : "Auto-route")),
    )
    .child(pills)
    .child(
      div()
        .w_full()
        .min_h(dc.text.multi ? 96 : 30)
        .px(8)
        .py(6)
        .rounded(7)
        .bg(t.background)
        .border_1()
        .border_color(t.input || t.border)
        .child(textAreaElement(dc.text)),
    );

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
            .child(div().text_size(11).text_color(t.accent).truncate().child(url.replace(/^https?:\/\//i, "").slice(0, 40)))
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

  if (dc.error) {
    root.child(pill(t, dc.error, { fg: t.blocked || t.accent }));
  }

  return root.child(
    base.h_flex()
      .justify_between()
      .items_center()
      .gap(6)
      .child(div().text_size(10.5).text_color(t.dim || t.muted).child(dc.sentLabel || "Ctrl/⌘+Enter to send · 6s undo"))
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
