// Empty state when the whole queue is clear: Balance Deck quote card (shuffled without
// repeats via steer_core.nextBalanceCardId + localStorage), 👍 / 👎 votes with a compact
// downvote modal (reason chips + 280-char note), and a collapsible Daily Pulse bar.

import { div } from "gpui-kit";
import { h_flex, v_flex, Input } from "gpui-base";
import { nextBalanceCardId, pulseChip } from "./steer_core.js";
import { actionButton, iconEl, semanticColors, tint, workspaceLabel } from "./ui.js";

export const BALANCE_SEEN_KEY = "steer:balance-seen";
export const DOWNVOTE_REASONS = ["Too generic", "Wrong tone", "Not my season"];
export const DOWNVOTE_NOTE_MAX = 280;

export function readSeen() {
  try {
    if (typeof localStorage === "undefined") return [];
    const parsed = JSON.parse(localStorage.getItem(BALANCE_SEEN_KEY) || "[]");
    return Array.isArray(parsed) ? parsed.map(String).slice(-200) : [];
  } catch {
    return [];
  }
}

export function writeSeen(seen) {
  try {
    if (typeof localStorage !== "undefined") localStorage.setItem(BALANCE_SEEN_KEY, JSON.stringify(seen.slice(-200)));
  } catch {
    // Convenience only.
  }
}

/**
 * Merge a /api/state balance_deck payload into the cached deck. The server omits `cards`
 * when the client's X-Steer-Deck-Rev already matches, so keep the cached text then.
 */
export function mergeBalanceDeck(prev, incoming) {
  if (!incoming || typeof incoming !== "object") return prev || { rev: "", cards: [] };
  const cards = Array.isArray(incoming.cards) ? incoming.cards.filter((c) => c && c.id) : (prev?.cards || []);
  return { rev: String(incoming.rev || ""), pillar: String(incoming.pillar || prev?.pillar || ""), cards };
}

/** Pick (or keep) the current card id; advances without repeats when `advance` is set. */
export function pickBalanceCard(v, { advance = false, rand = Math.random } = {}) {
  const ids = (v.balanceDeck?.cards || []).map((c) => String(c.id));
  if (!ids.length) {
    v.balanceCardId = "";
    return "";
  }
  if (!advance && v.balanceCardId && ids.includes(v.balanceCardId)) return v.balanceCardId;
  const { id, seen } = nextBalanceCardId(ids, readSeen(), rand);
  writeSeen(seen);
  v.balanceCardId = id;
  return id;
}

function renderPulseBar(v, t) {
  const rows = Array.isArray(v.dailyPulse) ? v.dailyPulse : [];
  if (!rows.length) return null;
  const sc = semanticColors(t);
  const toneColor = { decision: sc.decision, action: sc.action, urgent: sc.alertUrgent, watch: sc.alertWatch, muted: t.muted };
  const open = Boolean(v.pulseOpen);
  const bar = v_flex()
    .w_full()
    .gap(6)
    .child(
      h_flex()
        .id("steer-pulse-toggle")
        .items_center()
        .justify_between()
        .px(8)
        .py(5)
        .rounded(7)
        .bg(t.raised)
        .cursor_pointer()
        .on_click((_e, cx) => {
          v.pulseOpen = !v.pulseOpen;
          cx.notify();
        })
        .child(div().text_size(11).font_semibold().text_color(t.foreground).child(`${open ? "▾" : "▸"} Daily Pulse`))
        .child(div().text_size(10.5).text_color(t.muted).child(`${rows.length} ${rows.length === 1 ? "team" : "teams"}`)),
    );
  if (open) {
    bar.child(
      h_flex()
        .flex_wrap()
        .gap(5)
        .children(
          rows.map((row) => {
            const chip = pulseChip(row);
            const color = toneColor[chip.tone] || t.muted;
            return h_flex()
              .id(`pulse-chip-${chip.owner}`)
              .gap(5)
              .items_center()
              .px(7)
              .py(3)
              .rounded(99)
              .bg(tint(color, "1c"))
              .border_1()
              .border_color(tint(color, "55"))
              .child(div().text_size(11).font_semibold().text_color(t.foreground).child(workspaceLabel(chip.owner, v.workspaces)))
              .child(div().text_size(10.5).font_semibold().text_color(color).child(chip.label));
          }),
        ),
    );
  }
  return bar;
}

function renderDownvoteModal(v, t, card) {
  const dv = v.downvote;
  const sc = semanticColors(t);
  return v_flex()
    .id("steer-downvote")
    .w_full()
    .p(10)
    .gap(7)
    .rounded(9)
    .bg(t.popover || t.background)
    .border_1()
    .border_color(t.input || t.border)
    .child(div().text_size(12.5).font_semibold().text_color(t.foreground).child("Not this one — why?"))
    .child(div().text_size(11).text_color(t.muted).truncate().child(String(card.text || "")))
    .child(
      h_flex()
        .flex_wrap()
        .gap(5)
        .children(
          DOWNVOTE_REASONS.map((reason, idx) => {
            const active = dv.reason === reason;
            return h_flex()
              .id(`downvote-reason-${idx}`)
              .px(8)
              .py(3)
              .rounded(99)
              .bg(active ? tint(t.accent, "24") : t.raised)
              .border_1()
              .border_color(active ? t.accent : t.border)
              .cursor_pointer()
              .on_click((_e, cx) => {
                dv.reason = active ? "" : reason;
                cx.notify();
              })
              .child(div().text_size(11).font_semibold().text_color(active ? t.accent : t.foreground).child(reason));
          }),
        ),
    )
    .child(
      div()
        .w_full()
        .h(30)
        .px(8)
        .rounded(6)
        .bg(t.background)
        .border_1()
        .border_color(t.input || t.border)
        .flex()
        .items_center()
        .child(Input.new(dv.noteInput)),
    )
    .when(Boolean(dv.error), (el) => el.child(div().text_size(11).text_color(sc.alertUrgent).child(dv.error)))
    .child(
      h_flex()
        .justify_between()
        .gap(6)
        .child(actionButton(t, { id: "downvote-cancel", label: "Cancel", onClick: (_e, cx) => v.closeDownvote(cx) }))
        .child(
          actionButton(t, {
            id: "downvote-send",
            label: "Hide this card",
            icon: "thumbs-down",
            variant: "primary",
            disabled: dv.busy,
            onClick: (_e, cx) => v.submitDownvote(cx),
          }),
        ),
    );
}

/**
 * All-clear empty state. Returns the Balance Deck card (or a calm fallback) plus Daily Pulse.
 */
export function renderBalanceDeck(v, t) {
  const id = pickBalanceCard(v);
  const card = (v.balanceDeck?.cards || []).find((c) => String(c.id) === id) || null;
  const root = v_flex().w_full().gap(8);

  if (!card) {
    root.child(
      v_flex()
        .p(16)
        .gap(4)
        .items_center()
        .rounded(9)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(div().text_size(13).font_semibold().text_color(t.foreground).child("All clear"))
        .child(div().text_size(11.5).text_color(t.muted).child("No open decisions, actions, or alerts right now.")),
    );
  } else if (v.downvote && v.downvote.cardId === card.id) {
    root.child(renderDownvoteModal(v, t, card));
  } else {
    root.child(
      v_flex()
        .id(`balance-card-${card.id}`)
        .p(14)
        .gap(8)
        .rounded(9)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(div().text_size(10.5).font_semibold().text_color(t.muted).child(String(card.kicker || "All clear").toUpperCase()))
        .child(div().text_size(13.5).text_color(t.foreground).child(String(card.text || "")))
        .when(Boolean(card.author), (el) => el.child(div().text_size(11).text_color(t.dim || t.muted).child(`— ${card.author}`)))
        .child(
          h_flex()
            .gap(6)
            .justify_between()
            .child(div().text_size(10.5).text_color(t.dim || t.muted).child("Queue clear"))
            .child(
              h_flex()
                .gap(5)
                .child(
                  h_flex()
                    .id("balance-up")
                    .size(26)
                    .items_center()
                    .justify_center()
                    .rounded(6)
                    .cursor_pointer()
                    .hover((s) => s.bg(t.raised))
                    .on_click((_e, cx) => v.voteBalanceUp(card.id, cx))
                    .child(iconEl("thumbs-up", 13, t.muted)),
                )
                .child(
                  h_flex()
                    .id("balance-down")
                    .size(26)
                    .items_center()
                    .justify_center()
                    .rounded(6)
                    .cursor_pointer()
                    .hover((s) => s.bg(t.raised))
                    .on_click((_e, cx) => v.openDownvote(card.id, cx))
                    .child(iconEl("thumbs-down", 13, t.muted)),
                ),
            ),
        ),
    );
  }

  const pulse = renderPulseBar(v, t);
  if (pulse) root.child(pulse);
  return root;
}
