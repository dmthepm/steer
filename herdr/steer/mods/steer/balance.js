// Empty state when the whole queue is clear: Balance Deck quote card (shuffled without
// repeats via steer_core.nextBalanceCardId + localStorage), 👍 / 👎 votes with a compact
// downvote modal (reason chips + 280-char note), and the quiet footer strip (HS199 = A / D182):
// one calm, label-free line (status dot + summary + team micro-dots + chevron) that expands into
// Active Alerts, Parked Actions and Live Teams with 1-tap Catch me up.
//
// render() stays pure: the card is picked (and the seen list written) only from handlers.

import { div } from "gpui-kit";
import { h_flex, v_flex, Input } from "gpui-base";
import {
  catchupButtonState,
  collectActiveAlerts,
  completedTodayFromStats,
  nextBalanceCardId,
  quietAlertRows,
  quietTeamRows,
  summarizeQuietPulseStrip,
} from "./steer_core.js";
import { actionButton, iconEl, semanticColors, styledInputField, tint, typeScale } from "./ui.js";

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

/** The card shown right now, without side effects (pickBalanceCard runs from handlers). */
export function currentBalanceCard(v) {
  const cards = Array.isArray(v.balanceDeck?.cards) ? v.balanceDeck.cards : [];
  return cards.find((c) => String(c.id) === v.balanceCardId) || cards[0] || null;
}

/** Alert cards from /api/state plus Incident Watch alerts from the last /api/system load. */
export function quietAlertList(v) {
  return quietAlertRows(v.activeAlerts, collectActiveAlerts(v.system?.data?.incident_watch));
}

/** Inputs for steer_core.summarizeQuietPulseStrip; in-flight requests stay with Activity, not the strip. */
export function quietStripInputs(v) {
  return {
    pulse: Array.isArray(v.dailyPulse) ? v.dailyPulse : [],
    alerts: quietAlertList(v).map((a) => ({ severity: a.urgent ? "urgent" : "watch" })),
    parkedCount: Array.isArray(v.parkedActions) ? v.parkedActions.length : 0,
    completedToday: completedTodayFromStats(v.recentStats),
  };
}

export function quietToneColor(t, sc, tone) {
  if (tone === "urgent") return sc.alertUrgent;
  if (tone === "watch") return sc.alertWatch;
  if (tone === "active") return sc.alertResolved;
  if (tone === "decision") return sc.decision;
  if (tone === "action") return sc.action;
  return t.dim || t.muted;
}

function stripSection(t, title, ts) {
  return div().pt(4).text_size(ts.pill).font_semibold().text_color(t.muted).child(title.toUpperCase());
}

function renderQuietExpansion(v, t, sc) {
  const ts = typeScale();
  const body = v_flex().id("steer-quiet-body").w_full().px(12).pb(12).gap(8);
  const alerts = quietAlertList(v);
  if (alerts.length) {
    body.child(stripSection(t, "Active Alerts", ts));
    body.children(alerts.map((a, idx) => {
      const color = a.urgent ? sc.alertUrgent : sc.alertWatch;
      return h_flex()
        .id(a.code && a.owner ? `quiet-alert-${a.owner}-${a.code}` : `quiet-alert-${idx}`)
        .w_full()
        .gap(8)
        .px(8)
        .py(8)
        .items_center()
        .rounded(6)
        .bg(tint(color, "14"))
        .cursor_pointer()
        .hover((s) => s.bg(tint(color, "24")))
        .on_click((_e, cx) => (a.code && a.owner ? v.openDetail(a.code, cx, { owner: a.owner }) : v.setMissionView("live", cx)))
        .child(div().size(7).rounded(999).bg(color).flex_none())
        .child(div().flex_1().min_w(0).text_size(ts.sub).font_semibold().text_color(t.foreground).truncate().child(a.label))
        .child(div().text_size(ts.pill).text_color(t.muted).flex_none().child(String(a.code || "")));
    }));
  }
  const parked = Array.isArray(v.parkedActions) ? v.parkedActions.length : 0;
  if (parked) {
    body.child(stripSection(t, "Parked Actions", ts));
    body.child(
      h_flex()
        .id("quiet-parked")
        .w_full()
        .gap(8)
        .px(8)
        .py(8)
        .items_center()
        .rounded(6)
        .bg(tint(sc.action, "16"))
        .border_1()
        .border_color(tint(sc.action, "44"))
        .cursor_pointer()
        .hover((s) => s.bg(tint(sc.action, "26")))
        .on_click((_e, cx) => v.jumpToMyActions(cx))
        .child(div().w(3).h(14).rounded(2).bg(sc.action).flex_none())
        .child(div().flex_1().text_size(ts.sub).font_semibold().text_color(t.foreground).child(`${parked} parked in My Actions`))
        .child(div().text_size(ts.sub).text_color(sc.action).child("Open ›")),
    );
  }
  const teams = quietTeamRows(v.dailyPulse, v.workspaces);
  if (teams.length) {
    body.child(stripSection(t, "Live Teams", ts));
    body.children(teams.map((row) => {
      const color = quietToneColor(t, sc, row.tone);
      const st = catchupButtonState(row.owner, v.catchupCooldowns);
      return h_flex()
        .id(`quiet-team-${row.owner}`)
        .w_full()
        .gap(8)
        .px(8)
        .py(4)
        .items_center()
        .rounded(6)
        .cursor_pointer()
        .hover((s) => s.bg(t.raised))
        .on_click((_e, cx) => v.openPulseTeam(row, cx))
        .child(div().size(7).rounded(999).bg(color).flex_none())
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(1)
            .child(
              h_flex()
                .gap(8)
                .items_center()
                .child(div().flex_none().text_size(ts.sub).font_semibold().text_color(t.foreground).child(row.label))
                // Waiting on you reads as the blocking card's subject (core waitingPill), so the chip may clip.
                .child(div().id(`quiet-team-chip-${row.owner}`).min_w(0).text_size(ts.pill).font_semibold().text_color(color).truncate().child(row.chip)),
            )
            .when(Boolean(row.line), (el) => el.child(div().text_size(ts.pill).text_color(t.muted).truncate().child(row.line))),
        )
        .child(
          actionButton(t, {
            id: `quiet-catchup-${row.owner}`,
            label: v.catchupBusy === row.owner ? "Requesting…" : st.label,
            variant: "subtle",
            disabled: st.cooling || Boolean(v.catchupBusy),
            onClick: (_e, cx) => v.requestWorkspaceCatchup(row.owner, cx),
          }),
        );
    }));
  }
  if (!alerts.length && !parked && !teams.length) {
    body.child(div().text_size(ts.sub).text_color(t.muted).child("Nothing running and nothing waiting. Enjoy it."));
  }
  return body;
}

/** Quiet footer strip: dot + one calm line + team micro-dots + chevron; no "Daily Pulse" label. */
export function renderQuietStrip(v, t) {
  const ts = typeScale();
  const sc = semanticColors(t);
  const summary = summarizeQuietPulseStrip(quietStripInputs(v));
  const open = Boolean(v.pulseOpen);
  const color = quietToneColor(t, sc, summary.tone);
  const strip = v_flex()
    .id("steer-quiet-strip")
    .w_full()
    .rounded(10)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .id("steer-pulse-toggle")
        .w_full()
        .h(34)
        .px(12)
        .gap(8)
        .items_center()
        .cursor_pointer()
        .on_click((_e, cx) => {
          v.pulseOpen = !v.pulseOpen;
          cx.notify();
        })
        .child(div().size(7).rounded(999).bg(color).flex_none())
        .child(div().id("steer-quiet-summary").flex_1().min_w(0).text_size(ts.sub).font_semibold().text_color(t.foreground).truncate().child(summary.text))
        .child(
          h_flex().gap(4).items_center().flex_none().children(
            summary.teams.slice(0, 6).map((tm) => div().id(`quiet-dot-${tm.owner}`).size(5).rounded(999).bg(quietToneColor(t, sc, tm.tone))),
          ),
        )
        .child(div().text_size(ts.sub).text_color(t.muted).flex_none().child(open ? "⌄" : "›")),
    );
  if (open) strip.child(renderQuietExpansion(v, t, sc));
  return strip;
}

function renderDownvoteModal(v, t, card) {
  const ts = typeScale();
  const dv = v.downvote;
  const sc = semanticColors(t);
  return v_flex()
    .id("steer-downvote")
    .w_full()
    .p(12)
    .gap(8)
    .rounded(10)
    .bg(t.popover || t.background)
    .border_1()
    .border_color(t.input || t.border)
    .child(div().text_size(ts.cardTitle).font_semibold().text_color(t.foreground).child("Not this one — why?"))
    .child(div().text_size(ts.sub).text_color(t.muted).truncate().child(String(card.text || "")))
    .child(
      h_flex()
        .flex_wrap()
        .gap(4)
        .children(
          DOWNVOTE_REASONS.map((reason, idx) => {
            const active = dv.reason === reason;
            return h_flex()
              .id(`downvote-reason-${idx}`)
              .px(8)
              .py(4)
              .rounded(999)
              .bg(active ? tint(t.accent, "24") : t.raised)
              .border_1()
              .border_color(active ? t.accent : t.border)
              .cursor_pointer()
              .on_click((_e, cx) => {
                dv.reason = active ? "" : reason;
                cx.notify();
              })
              .child(div().text_size(ts.pill).font_semibold().text_color(active ? t.accent : t.foreground).child(reason));
          }),
        ),
    )
    .child(styledInputField(t, Input.new(dv.noteInput)))
    .when(Boolean(dv.error), (el) => el.child(div().text_size(ts.sub).text_color(sc.alertUrgent).child(dv.error)))
    .child(
      h_flex()
        .justify_between()
        .gap(8)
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
 * All-clear empty state. Returns the Balance Deck card (or a calm fallback) plus the quiet strip.
 */
export function renderBalanceDeck(v, t) {
  const ts = typeScale();
  const card = currentBalanceCard(v);
  const root = v_flex().w_full().gap(8);

  if (!card) {
    root.child(
      v_flex()
        .p(16)
        .gap(4)
        .items_center()
        .rounded(10)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(div().text_size(ts.heading).font_semibold().text_color(t.foreground).child("All clear"))
        .child(div().text_size(ts.body).text_color(t.muted).child("No open decisions, actions, or alerts right now.")),
    );
  } else if (v.downvote && v.downvote.cardId === card.id) {
    root.child(renderDownvoteModal(v, t, card));
  } else {
    root.child(
      v_flex()
        .id(`balance-card-${card.id}`)
        .p(16)
        .gap(8)
        .rounded(10)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(div().text_size(ts.pill).font_semibold().text_color(t.muted).child(String(card.kicker || "All clear").toUpperCase()))
        .child(div().text_size(ts.title).text_color(t.foreground).child(String(card.text || "")))
        .when(Boolean(card.author), (el) => el.child(div().id("balance-author").pt(2).pb(12).text_size(ts.sub).text_color(t.dim || t.muted).child(`— ${card.author}`)))
        .child(div().id("balance-divider").w_full().h(1).bg(t.border))
        .child(
          h_flex()
            .pt(2)
            .gap(8)
            .justify_between()
            .child(div().text_size(ts.pill).text_color(t.dim || t.muted).child("Queue clear"))
            .child(
              h_flex()
                .gap(4)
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

  root.child(renderQuietStrip(v, t));
  return root;
}
