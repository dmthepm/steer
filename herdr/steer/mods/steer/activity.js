// The two doors' feeds (PWA parity): Agents (Fleet's first tab) and You (Later · History · Settings).
//
//   Agents  — one card per workspace (core agentsCards): its team row (system.js renderTeamRow: status, quiet
//             duration, inline operator priority, agents) and, inside the same card, its requests in flight
//             (All | Working | Acked filter, clean status, reply callout, Nudge with 12s deferred Undo, Hide).
//             Paused waits gather in one Waiting card; an alert shows as one line that opens Machine.
//   You     — Later: parked My Actions (cobalt rail, To deck) + Snoozed cards (Wake).
//             History: Workspace ledger: GET /api/recent?group=thread&window=today|week|all (q= searches all
//             time). One hairline card per workspace (System pinned, then a hairline), one row per thread with
//             its outcome. Expanded cards finish loading automatically; closed cards keep their total. Both
//             clients share the state and request rules (steer_core.js): counts and cursors come from the server.
//             Settings: the setup view (mission.js draws it full width under the same Later · History · Settings row).
//
// Mission Control shows the feed as a resizable left rail (shared splitter with Deck) beside
// the Detail canvas ("split"); the drawer shows the feed alone and Detail replaces it ("stack").

import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { settings } from "herdr";
import * as base from "gpui-base";
import { actionStepsCountLabel, detailSysButton, renderDetailView } from "./cards.js";
import { SPLITTER_PX, isCompactMissionWidth, missionRailWidth, renderCompactBackBar, renderSplitHandle } from "./mission.js";
import { fleetTeams, renderTeamRow, renderTeamsEmpty } from "./system.js";
import {
  HISTORY_REFRESH_MS,
  HISTORY_RELOAD,
  HISTORY_REST,
  HISTORY_WINDOWS,
  activityCounts,
  agentsCards,
  beginHistoryLoad,
  fleetAlertLine,
  cleanHistoryQuery,
  endHistoryLoad,
  formatHistoryOutcome,
  groupHistoryByWorkspace,
  nextHistoryLoad,
  historyRefreshDue,
  historyNoteLine,
  historyRowTitle,
  newHistoryState,
  resetHistory,
  historyThreadsLabel,
  historyTimeLabel,
  providerMark,
  PROVIDER_MARK_LABELS,
  stripWirePrefix,
} from "./steer_core.js";
import {
  actionButton, chip, countBubble, formatWakeTime, iconEl, logicalPx, ownerBadge, pill, providerMarkEl, relativeTime, replyCallout,
  semanticColors, squareDot, styledInputField, typeScale,
} from "./ui.js";

/** You's one row: Later (its own place, first) · History · Settings. */
export const YOU_SECTIONS = Object.freeze([
  Object.freeze({ id: "later", label: "Later" }),
  Object.freeze({ id: "history", label: "History" }),
  Object.freeze({ id: "settings", label: "Settings" }),
]);

export const WORKING_FILTERS = Object.freeze([
  Object.freeze({ id: "all", label: "All" }),
  Object.freeze({ id: "active", label: "Working" }),
  Object.freeze({ id: "acked", label: "Acked" }),
]);

const DUMP_SUBJECT_SENTINEL = "Thought dump";

export function newActivityState() {
  return {
    // You's shown section: "later" | "history" | "settings".
    segment: "later",
    workingFilter: "all",
    searchOpen: false,
    collapsed: new Set(),
    // Fleet › Agents: workspaces whose In flight rows are folded (apart from History's `collapsed`).
    flightCollapsed: new Set(),
    searchSeq: 0,
    error: "",
    // The History ledger: window, q, items, counts, more and its request bookkeeping, shared with the PWA.
    ...newHistoryState(),
  };
}

/** Filter Waiting items by "all" | "active" (live working) | "acked" (agent sent waiting_ack). */
export function filterWorkingItems(waiting, filter = "all") {
  const list = Array.isArray(waiting) ? waiting.filter(Boolean) : [];
  if (filter === "active") return list.filter((w) => Boolean(w.active_working_since));
  if (filter === "acked") {
    return list.filter((w) => Boolean(w.waiting_ack && typeof w.waiting_ack.status === "string" && w.waiting_ack.status.trim()));
  }
  return list;
}

/** Agent-named Thought Dump title (D196/D197): keep non-sentinel subject, fallback cleanly. */
export function activityRowTitle(r) {
  const rawSubj = String(r?.subject || "").trim();
  if (r?.kind === "dump" || rawSubj === DUMP_SUBJECT_SENTINEL) {
    return rawSubj && rawSubj !== DUMP_SUBJECT_SENTINEL ? rawSubj : DUMP_SUBJECT_SENTINEL;
  }
  return rawSubj || String(r?.summary || "").slice(0, 48) || String(r?.code || "(untitled)");
}

/** Switch You's section ("later" | "history" | "settings") from a handler. */
export function setActivitySegment(v, seg, cx) {
  const next = YOU_SECTIONS.some((s) => s.id === seg) ? seg : "later";
  if (next === "settings" || v.activity.segment === "settings") {
    // Settings is You's own view (the setup form): route it through the view grammar so the drawer and
    // Mission both show (or leave) it the same way.
    if (typeof v.setMissionView === "function") return v.setMissionView(`you:${next}`, cx);
  }
  v.activity.segment = next;
  if (next === "history" && refreshActivity(v, cx, 0)) return;
  cx.notify();
}

export function setWorkingFilter(v, filter, cx) {
  if (!WORKING_FILTERS.some((f) => f.id === filter)) return;
  v.activity.workingFilter = filter;
  cx.notify();
}

function isHistoryVisible(v) {
  const covered = v.detailCode && (v.role !== "mission"
    || (isCompactMissionWidth(v.missionWidth) && v.compactDrillOpen && v.detailItem));
  return !covered && !v.closed && v.poller.onScreen() && !v.poller.windowHidden()
    && v.currentJob() === "you" && v.activity.segment === "history";
}

/**
 * Fetch page 1 of the current History filter (all workspaces), or with `owner` the next rows of that one card. The
 * shared core decides what may be asked (beginHistoryLoad) and drops an answer that a newer filter or page 1 has
 * replaced (endHistoryLoad), so cards load side by side and ranges never mix.
 */
export function loadActivity(v, cx, { owner = "", automatic = false } = {}) {
  if (automatic && !isHistoryVisible(v)) return false;
  const api = v.client();
  const a = v.activity;
  if (!api) return false;
  const ticket = beginHistoryLoad(a, owner, { automatic });
  if (!ticket) return false;
  a.error = "";
  cx.notify();
  cx.spawn(async (cx) => {
    let page = null;
    let message = "";
    try {
      page = await api.getRecent(ticket.query);
    } catch (err) {
      message = err?.message || "";
    }
    if (v.closed) return;
    const done = endHistoryLoad(a, ticket, page);
    if (!done) return;
    // The server refused a stale cursor: the core emptied the ledger, so ask for page 1 of the same range.
    if (done === HISTORY_RELOAD) {
      if (a.drain.restarts > 1) {
        a.drain = null;
        a.refreshRequested = false;
        a.failed = true;
        a.error = "History changed while loading. Reopen History to retry.";
        return cx.notify();
      }
      if (!isHistoryVisible(v)) return cx.notify();
      return void loadActivity(v, cx, { automatic: true });
    }
    if (page?.stats && typeof page.stats === "object" && !a.errors.includes(owner)) v.recentStats = page.stats;
    a.error = page ? "" : message || "Could not load activity.";
    if (isHistoryVisible(v) && a.refreshRequested && historyRefreshDue(a)) {
      loadActivity(v, cx);
      return;
    }
    const next = nextHistoryLoad(a, a.collapsed, { paused: !isHistoryVisible(v) });
    cx.notify();
    if (next !== null) loadActivity(v, cx, { owner: next, automatic: true });
  });
  return true;
}

/**
 * Refresh the ledger when it is unpaged, idle and at least `maxAgeMs` old: 0 when Activity or History is reopened,
 * the default on each state poll while History is showing. Reopen and day changes also refresh paged rows.
 */
export function refreshActivity(v, cx, maxAgeMs = HISTORY_REFRESH_MS) {
  const due = historyRefreshDue(v.activity, Date.now(), maxAgeMs);
  if (!isHistoryVisible(v)) return false;
  if (due) return loadActivity(v, cx);
  const next = nextHistoryLoad(v.activity, v.activity.collapsed);
  return next !== null && loadActivity(v, cx, { owner: next, automatic: true });
}

/** Pick a History date window (Today · This week · All time); clears any search. */
export function setHistoryWindow(v, win, cx) {
  if (win !== "earlier" && !HISTORY_WINDOWS.some((w) => w.id === win)) return;
  v.activity.searchSeq++; // cancels a pending debounced search
  v.historyInput?.set_value?.("");
  reloadHistory(v, cx, { window: win, q: "" });
}

/** Run a History search now (q bounded by the shared helper; an empty q goes back to the window). */
export function setHistoryQuery(v, raw, cx) {
  v.activity.searchSeq++;
  const q = cleanHistoryQuery(raw);
  if (q === v.activity.q) return;
  reloadHistory(v, cx, { q });
}

function reloadHistory(v, cx, filter) {
  const a = v.activity;
  a.segment = "history";
  resetHistory(a, filter);
  loadActivity(v, cx);
}

export function toggleHistorySearch(v, cx) {
  const a = v.activity;
  a.searchOpen = !a.searchOpen;
  if (a.searchOpen) v.historyInput?.focus?.();
  else {
    a.searchSeq++;
    v.historyInput?.set_value?.("");
    v.restoreTriageFocus?.(v.historyInput);
    if (a.q) return setHistoryQuery(v, "", cx);
  }
  cx.notify();
}

/** Typing in the search field: a 250ms debounce, then search (Enter searches at once, Escape closes). */
export function onHistorySearchKey(v, e, cx) {
  const key = String(e?.key ?? e?.keystroke?.key ?? "").toLowerCase();
  if (key === "escape") return toggleHistorySearch(v, cx);
  const seq = ++v.activity.searchSeq;
  const run = () => {
    if (!v.closed && seq === v.activity.searchSeq) setHistoryQuery(v, v.historyInput?.value?.() || "", cx);
  };
  if (key === "enter" || !cx?.timer?.after) run();
  else cx.timer.after(250, run);
}

export function toggleHistoryGroup(v, owner, cx) {
  const set = v.activity.collapsed;
  if (set.has(owner)) {
    set.delete(owner);
    loadActivity(v, cx, { owner });
  } else set.add(owner);
  cx.notify();
}

/** Fold or open one workspace's In flight rows on Fleet › Agents; its count stays on the head. */
export function toggleFlightGroup(v, owner, cx) {
  const set = v.activity.flightCollapsed;
  if (set.has(owner)) set.delete(owner);
  else set.add(owner);
  cx.notify();
}

function filterChip(t, id, label, active, onClick, { mark = false } = {}) {
  return chip(t, { id, label, active, isSystem: mark, onClick });
}

/** You's one row, Later · History · Settings: the same chip row as the filters (ink-inverted active), with counts. */
export function renderYouSectionBar(v, t) {
  const c = activityCounts(v);
  const seg = v.activity.segment || "later";
  const countFor = (id) => (id === "later" ? c.later : id === "history" ? c.history : 0);
  return h_flex()
    .id("activity-seg-bar")
    .w_full()
    .gap(6)
    .items_center()
    .flex_wrap()
    .flex_none()
    .children(
      YOU_SECTIONS.map((s) => {
        const n = countFor(s.id);
        return chip(t, {
          id: `activity-seg-${s.id}`,
          label: s.label,
          active: seg === s.id,
          count: n > 0 ? n : null,
          onClick: (_e, cx) => setActivitySegment(v, s.id, cx),
        });
      }),
    );
}

/* ---- Agents (Fleet's first tab): one card per workspace, its requests in flight inside ---- */

/** One request in flight: title, the agent's reply callout or live line, your words, Nudge + Hide. */
export function renderWorkingRow(v, t, sc, w) {
  const selected = v.detailCode === w.code;
  const isDump = w.kind === "dump";
  const title = activityRowTitle(w);
  const targetRole = (w.target_agent && w.target_agent !== `${w.owner}-orchestrator`) ? String(w.target_agent) : "";
  const age = relativeTime(w.waiting_since || w.resolved_at);
  const isWorking = Boolean(w.active_working_since);
  const ackStatus = (w.waiting_ack && typeof w.waiting_ack.status === "string") ? w.waiting_ack.status.trim() : "";
  const ackAgo = ackStatus && w.waiting_ack.at ? relativeTime(w.waiting_ack.at) : "";
  const liveLabel = !ackStatus && typeof w.live_label === "string" ? w.live_label.trim() : "";
  const ackAtMs = w.waiting_ack?.at ? Date.parse(w.waiting_ack.at) : 0;
  const nudgeAtMs = w.last_nudged_at ? Date.parse(w.last_nudged_at) : 0;
  const showNudged = Boolean(w.last_nudged_at) && (!ackAtMs || nudgeAtMs > ackAtMs);
  const metaBits = [
    targetRole,
    !ackStatus && PROVIDER_MARK_LABELS[w.review_target] ? `Asked ${PROVIDER_MARK_LABELS[w.review_target]}` : "",
    age ? `${isDump ? "Sent" : "Replied"} ${age}` : "",
    showNudged ? `Nudged ${relativeTime(w.last_nudged_at)}` : "",
  ].filter(Boolean);
  const preview = isDump
    ? String(w.summary || "").replace(/\s+/g, " ").trim().slice(0, 110)
    : stripWirePrefix(w.reply_text || "");
  const nudged = Boolean(v.nudgePending?.has(w.code)) || Boolean(w.nudge_cooldown_until && Date.parse(w.nudge_cooldown_until) > Date.now());
  const mark = providerMarkEl(providerMark(ackStatus ? w.waiting_ack : w.agent_model), t.muted);

  return v_flex()
    .id(`activity-working-row-${w.code}`)
    .w_full()
    .px(14)
    .py(12)
    .gap(6)
    .border_t(1)
    .border_color(t.border)
    .when(selected, (el) => el.bg(t.raised))
    .cursor_pointer()
    .hover((s) => s.bg(t.hover || t.raised))
    .on_click((_e, cx) => v.openDetail(w.code, cx))
    .when(metaBits.length > 0 || isWorking, (el) =>
      el.child(
        h_flex()
          .id(`activity-working-meta-${w.code}`)
          .gap(6)
          .items_center()
          .min_w(0)
          // Working = the square violet mark (Dither: square while calm).
          .when(isWorking, (row) => row.child(squareDot(sc.rec, { id: `activity-working-mark-${w.code}` })).child(div().flex_none().text_size(typeScale().pill).font_semibold().text_color(sc.rec).child("Working")))
          .when(metaBits.length > 0, (row) => row.child(div().min_w(0).text_size(typeScale().pill).text_color(t.muted).truncate().child(`${isWorking ? "· " : ""}${metaBits.join(" · ")}`))),
      ),
    )
    .child(div().text_size(typeScale().cardTitle).font_bold().text_color(t.foreground).truncate().child(title))
    .when(Boolean(ackStatus), (el) =>
      // The agent's reply: one violet 2px-rule callout, wrapped (never painted amber or cut to one line).
      el.child(replyCallout(t, sc, {
        id: `activity-ack-${w.code}`,
        mark,
        who: targetRole,
        at: ackAgo,
        body: ackStatus,
      })),
    )
    .when(Boolean(liveLabel), (el) =>
      el.child(h_flex().gap(6).items_center().min_w(0).children([mark].filter(Boolean))
        .child(div().flex_1().min_w(0).text_size(typeScale().sub).text_color(sc.rec).truncate().child(liveLabel))),
    )
    .when(Boolean(preview), (el) =>
      el.child(div().text_size(typeScale().sub).text_color(sc.body).truncate().child(preview)),
    )
    .child(
      h_flex()
        .gap(8)
        .pt(2)
        .when(w.delivery_status !== "queued", (el) =>
          el.child(
            actionButton(t, {
              id: `activity-nudge-${w.code}`,
              label: nudged ? "Nudged" : "Nudge",
              variant: "outlinePill",
              compact: true,
              disabled: nudged || v.busyCode === w.code,
              onClick: (_e, cx) => v.handleNudgeWaiting(w.code, cx),
            }),
          ),
        )
        .child(
          actionButton(t, {
            id: `activity-hide-${w.code}`,
            label: "Hide",
            variant: "quiet",
            compact: true,
            disabled: v.busyCode === w.code,
            onClick: (_e, cx) => v.handleDismissWaiting(w.code, cx),
          }),
        ),
    );
}

/** While anything alerts: one line at the top of Agents that opens Machine (where every alert keeps its actions). */
function renderFleetAlert(v, t, sc) {
  const line = fleetAlertLine(v.system?.data);
  if (!line) return null;
  const ts = typeScale();
  const color = line.level === "crit" ? sc.alertUrgent : (t.ansi3 || t.ansi11 || t.accent);
  return h_flex()
    .id("agents-alert-line")
    .w_full()
    .min_h(36)
    .px(12)
    .py(8)
    .gap(8)
    .items_center()
    .rounded(8)
    .border_1()
    .border_color(color)
    .bg(t.background)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover || t.raised))
    .on_click((_e, cx) => v.setMissionView("machine", cx))
    .child(div().size(7).rounded(999).flex_none().bg(color))
    .child(div().flex_1().min_w(0).text_size(ts.sub).font_semibold().text_color(t.foreground).truncate().child(line.text))
    .child(div().flex_none().text_size(ts.pill).text_color(t.muted).child("Machine ›"));
}

/** A workspace card's "In flight · N" rows (or the Waiting card's), under its head. A workspace's head folds
 * its rows (the PWA's flight:<owner>); the count stays visible while folded. */
function renderFlight(v, t, sc, owner, rows, { label = "In flight", foldable = true } = {}) {
  const ts = typeScale();
  const shut = foldable && Boolean(v.activity.flightCollapsed?.has(owner));
  const box = v_flex().id(`agents-flight-${owner}`).w_full().border_t(1).border_color(t.border);
  const head = h_flex()
    .id(`agents-flight-h-${owner}`)
    .px(14)
    .pt(10)
    .pb(2)
    .gap(6)
    .items_center()
    .child(squareDot(sc.rec, { id: `agents-flight-mark-${owner}` }))
    .child(div().text_size(ts.pill).font_bold().text_color(t.muted).child(label.toUpperCase()))
    .child(countBubble(t, rows.length));
  if (foldable) {
    head.min_h(44).pt(0).pb(0).cursor_pointer()
      .on_click((_e, cx) => toggleFlightGroup(v, owner, cx))
      .child(div().flex_1())
      .child(iconEl(shut ? "chevron-right" : "chevron-down", 14, t.muted));
  }
  box.child(head);
  return shut ? box : box.children(rows.map((w) => renderWorkingRow(v, t, sc, w)));
}

function agentsCard(t, id) {
  return v_flex().id(id).w_full().rounded(10).bg(t.background).border_1().border_color(t.border);
}

/** Fleet › Agents: the alert line, the In flight filter, then one card per workspace and the Waiting card. */
function renderAgentsFeed(v, t, sc) {
  const allWaiting = Array.isArray(v.waiting) ? v.waiting : [];
  const filter = v.activity.workingFilter || "all";
  const filtered = filterWorkingItems(allWaiting, filter);
  const box = v_flex().id("activity-pane-working").w_full().gap(8);
  const alert = renderFleetAlert(v, t, sc);
  if (alert) box.child(alert);
  if (allWaiting.length) {
    box.child(
      h_flex()
        .id("activity-working-filters")
        .gap(4)
        .flex_wrap()
        .children(
          WORKING_FILTERS.map((f) =>
            filterChip(
              t,
              `activity-working-filter-${f.id}`,
              f.label,
              filter === f.id,
              (_e, cx) => setWorkingFilter(v, f.id, cx),
            ),
          ),
        ),
    );
  }
  const teams = fleetTeams(v);
  const { cards, waits } = agentsCards(teams.reported ? teams.teams : [], filtered, { workspaces: v.workspaces || [], fresh: v.waitingFresh !== false });
  const ts = typeScale();
  // One list of workspace cards (Teams), then the Waiting card.
  const list = v_flex().id("sys-teams").w_full().gap(8);
  if (teams.reported) {
    const flight = cards.reduce((n, c) => n + c.working.length, 0) + waits.length;
    list.child(
      h_flex()
        .id("sys-teams-h")
        .w_full()
        .justify_between()
        .gap(8)
        .child(div().text_size(ts.pill).font_bold().text_color(t.muted).child(`TEAMS${teams.activeCount ? ` · ${teams.activeCount} ACTIVE` : ""}`))
        .when(flight > 0, (el) => el.child(div().text_size(ts.pill).text_color(t.muted).child(`${flight} in flight`))),
    );
  }
  for (const c of cards) {
    const card = agentsCard(t, `agents-card-${c.owner}`);
    if (c.team) card.child(renderTeamRow(v, t, sc, c.team, 0));
    else {
      card.child(
        h_flex()
          .id(`activity-working-head-${c.owner}`)
          .w_full()
          .min_h(48)
          .px(14)
          .gap(6)
          .items_center()
          .child(ownerBadge(t, c.owner, v.workspaces, { size: ts.sub, upper: true, color: t.foreground }))
          .child(div().text_size(ts.pill).text_color(t.muted).child(`${c.working.length} in flight`)),
      );
    }
    if (c.working.length) card.child(renderFlight(v, t, sc, c.owner, c.working));
    list.child(card);
  }
  if (waits.length) {
    list.child(agentsCard(t, "activity-working-waits").child(renderFlight(v, t, sc, "waits", waits, { label: "Paused", foldable: false })));
  }
  if (teams.reported || cards.length || waits.length) box.child(list);
  if (!cards.length && !waits.length) {
    if (allWaiting.length) {
      box.child(div().p(12).text_size(ts.sub).text_color(t.muted).child("No matching requests in this filter."));
    } else if (!teams.reported) {
      box.child(v.system?.data ? renderTeamsEmpty(v, t)
        : div().p(12).text_size(ts.sub).text_color(t.muted).child(v.system?.loading ? "Loading teams…" : "No agents working on replies right now."));
    }
  }
  return box;
}

/* ---- Later pane (Parked My Actions + Snoozed) ---- */

function renderLaterPane(v, t, sc) {
  const ts = typeScale();
  const parked = Array.isArray(v.parkedActions) ? v.parkedActions : [];
  const snoozed = Array.isArray(v.snoozed) ? v.snoozed : [];
  const box = v_flex().id("activity-pane-later").w_full().gap(8);

  if (!parked.length && !snoozed.length) {
    return box.child(div().p(12).text_size(ts.sub).text_color(t.muted).child("Nothing saved for later or snoozed."));
  }

  if (parked.length) {
    box.child(div().text_size(ts.pill).font_bold().text_color(sc.actionInk).child(`MY ACTIONS · ${parked.length}`));
    for (const item of parked) {
      const selected = v.detailCode === item.code;
      const stepsLbl = actionStepsCountLabel(item);
      const hint = String(item.action_meta?.hint || "").trim();
      const metaParts = stepsLbl ? ` · ${stepsLbl}` : "";
      box.child(
        h_flex()
          .id(`activity-parked-${item.code}`)
          .w_full()
          .items_stretch()
          .rounded(10)
          .bg(selected ? t.raised : t.background)
          .border_1()
          .border_color(selected ? sc.selection : t.border)
          .cursor_pointer()
          .hover((s) => s.border_color(selected ? sc.selection : (t.input || t.border)))
          .on_click((_e, cx) => v.openDetail(item.code, cx))
          .child(div().w(3).bg(sc.action).flex_none())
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
                  .child(div().text_size(ts.cardTitle).font_semibold().text_color(t.foreground).truncate().child(String(item.subject || item.code)))
                  .child(
                    h_flex()
                      .gap(4)
                      .items_center()
                      .child(ownerBadge(t, item.owner, v.workspaces, { size: ts.pill, suffix: metaParts }))
                      .when(Boolean(hint), (el) => el.child(pill(t, hint, { fg: t.muted, bg: t.raised, size: ts.pill }))),
                  ),
              )
              .child(
                actionButton(t, {
                  id: `activity-parked-restore-${item.code}`,
                  label: "To deck",
                  variant: "secondary",
                  compact: true,
                  disabled: v.busyCode === item.code,
                  onClick: (_e, cx) => v.handleParkAction(item, false, cx),
                }),
              ),
          ),
      );
    }
  }

  if (snoozed.length) {
    box.child(div().pt(parked.length ? 4 : 0).text_size(ts.pill).font_semibold().text_color(t.muted).child(`SNOOZED · ${snoozed.length}`));
    for (const r of snoozed) {
      const selected = v.detailCode === r.code;
      const wake = formatWakeTime(r.snoozed_until);
      box.child(
        h_flex()
          .id(`activity-snoozed-${r.code}`)
          .w_full()
          .p(8)
          .gap(8)
          .items_center()
          .justify_between()
          .rounded(10)
          .bg(selected ? t.raised : t.background)
          .border_1()
          .border_color(selected ? sc.selection : t.border)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover || t.raised))
          .on_click((_e, cx) => v.openDetail(r.code, cx))
          .child(
            v_flex()
              .flex_1()
              .min_w(0)
              .gap(2)
              .child(
                h_flex().gap(6).items_center().min_w(0)
                  .child(ownerBadge(t, r.owner, v.workspaces, { size: ts.pill, color: t.foreground }))
                  .child(div().text_size(ts.cardTitle).font_semibold().text_color(t.foreground).truncate().child(String(r.subject || r.code))),
              )
              .when(Boolean(wake), (el) => el.child(div().text_size(ts.pill).text_color(t.muted).child(`Wakes ${wake}`))),
          )
          .child(
            actionButton(t, {
              id: `activity-wake-${r.code}`,
              label: "Wake",
              variant: "secondary",
              compact: true,
              disabled: v.busyCode === r.code,
              onClick: (_e, cx) => v.handleUnsnooze(r, cx),
            }),
          ),
      );
    }
  }
  return box;
}

/* ---- History pane: Workspace ledger (group=thread) ---- */

function renderHistoryBar(v, t) {
  const a = v.activity;
  return h_flex()
    .id("activity-history-bar")
    .w_full()
    .gap(4)
    .items_center()
    .flex_wrap()
    .flex_none()
    .children(HISTORY_WINDOWS.map((w) => chip(t, {
      id: `activity-window-${w.id}`,
      label: w.label,
      active: !a.q && a.window === w.id,
      onClick: (_e, cx) => setHistoryWindow(v, w.id, cx),
    })))
    .child(div().flex_1())
    .child(chip(t, {
      id: "activity-history-search",
      label: a.searchOpen ? "Close search" : "Search",
      active: a.searchOpen,
      onClick: (_e, cx) => toggleHistorySearch(v, cx),
    }));
}

function renderHistorySearch(v, t) {
  const field = v.historyInput && base.Input && typeof base.Input.new === "function"
    ? styledInputField(t, base.Input.new(v.historyInput), { height: 34 })
    : div();
  return h_flex()
    .id("activity-history-search-row")
    .w_full()
    .gap(6)
    .items_center()
    .flex_none()
    .on_key_down((e, cx) => onHistorySearchKey(v, e, cx))
    .child(div().flex_1().min_w(0).child(field))
    .child(actionButton(t, {
      id: "activity-history-search-clear",
      label: "Clear",
      icon: "x",
      variant: "quiet",
      compact: true,
      onClick: (_e, cx) => {
        v.historyInput?.set_value?.("");
        setHistoryQuery(v, "", cx);
      },
    }));
}

/** One thread row: N turns + mono time, the title, then the outcome line (shared formatHistoryOutcome). */
export function renderHistoryRow(v, t, r, nowMs = Date.now()) {
  const ts = typeScale();
  const sc = semanticColors(t);
  const code = String(r.root_code || r.code || "");
  // A row is (workspace, thread): the same code in another workspace is another row, and opens its own card.
  const selected = v.detailCode === code && (!v.detailOwner || v.detailOwner === r.owner);
  const turns = Number(r.turns) || 1;
  const o = formatHistoryOutcome(r.outcome), note = historyNoteLine(r);
  const outLine = h_flex().id(`activity-outcome-${code}`).gap(5).items_center().min_w(0);
  if (o.tone === "chose" && o.letter) {
    outLine.child(
      div().w(16).h(16).flex_none().rounded(4).border_1().border_color(sc.rec)
        .flex().items_center().justify_center()
        .child(div().text_size(ts.pill).font_semibold().text_color(sc.rec).child(o.letter)),
    );
  } else if (o.tone === "working") {
    outLine.child(squareDot(sc.rec, { size: 7 }));
  } else if (o.tone === "done") {
    outLine.child(iconEl("check", 12, sc.body));
  } else if (o.tone === "waiting") {
    outLine.child(squareDot(sc.alertWatch, { size: 7 }));
  }
  outLine
    .child(div().flex_none().text_size(ts.sub).font_semibold().text_color(o.tone === "waiting" ? sc.watchInk : sc.body).child(o.label))
    .when(Boolean(o.text), (el) => el.child(div().min_w(0).text_size(ts.sub).text_color(t.muted).truncate().child(`· ${o.text}`)));
  return v_flex()
    .id(`activity-row-${code}`)
    .w_full()
    .px(14)
    .py(10)
    .gap(3)
    .border_t(1)
    .border_color(t.border)
    .when(selected, (el) => el.bg(t.raised))
    .cursor_pointer()
    .hover((s) => s.bg(t.hover || t.raised))
    .on_click((_e, cx) => v.openDetail(code, cx, { owner: typeof r.owner === "string" ? r.owner : "" }))
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .when(turns > 1, (el) => el.child(pill(t, `${turns} turns`, { fg: sc.body, size: ts.pill })))
        .child(div().flex_1())
        .child(div().flex_none().text_size(ts.pill).text_color(t.muted).child(historyTimeLabel(r.last_at || r.resolved_at, nowMs))),
    )
    .child(div().w_full().text_size(ts.cardTitle).font_semibold().text_color(t.foreground).child(historyRowTitle(r)))
    .when(Boolean(note), (el) => el.child(div().w_full().text_size(ts.sub).text_color(sc.body).child(note)))
    .when(Boolean(r.outcome), (el) => el.child(outLine));
}

function renderHistoryPane(v, t, sc) {
  const ts = typeScale();
  const a = v.activity;
  const box = v_flex().id("activity-pane-history").w_full().gap(8);
  box.child(renderHistoryBar(v, t));
  if (a.searchOpen) box.child(renderHistorySearch(v, t));
  if (a.error) box.child(div().text_size(ts.sub).text_color(sc.urgentInk).child(a.error));
  const nowMs = Date.now();
  const loadStatus = (key) => a.errors.includes(key) ? actionButton(t, {
    id: `activity-history-retry-${key}`,
    label: "Could not load threads · Retry",
    variant: "secondary",
    onClick: (_e, cx) => loadActivity(v, cx, { owner: key }),
  }) : div().text_size(ts.sub).text_color(t.muted).child("Loading threads…");
  const groups = groupHistoryByWorkspace(a.items, { workspaces: v.workspaces || [], counts: a.counts, more: a.more, complete: a.loaded });
  for (const g of groups) {
    const shut = a.collapsed.has(g.owner);
    const group = v_flex()
      .id(`activity-history-group-${g.owner}`)
      .w_full()
      .rounded(10)
      .bg(t.background)
      .border_1()
      .border_color(t.border)
      .child(
        h_flex()
          .id(`activity-history-head-${g.owner}`)
          .w_full()
          .min_h(44)
          .px(14)
          .gap(8)
          .items_center()
          .cursor_pointer()
          .on_click((_e, cx) => toggleHistoryGroup(v, g.owner, cx))
          .child(ownerBadge(t, g.owner, v.workspaces, { size: ts.sub, upper: true, color: t.foreground }))
          .child(div().flex_none().text_size(ts.sub).text_color(t.muted).child(historyThreadsLabel(g.total)))
          .child(div().flex_1())
          .child(iconEl(shut ? "chevron-right" : "chevron-down", 14, t.muted)),
      );
    if (!shut) group.children(g.items.map((r) => renderHistoryRow(v, t, r, nowMs)));
    // Open cards finish automatically; failures can be retried in place.
    if (!shut && g.more) {
      group.child(div().w_full().px(14).py(10).border_t(1).border_color(t.border).child(loadStatus(g.owner)));
    }
    box.child(group);
    if (g.divider) box.child(div().id("activity-history-divider").w_full().h(1).my(4).bg(t.border));
  }
  // Older servers drain automatically before their workspace totals are known.
  if (groups.length && a.more?.[HISTORY_REST]) box.child(div().w_full().child(loadStatus(HISTORY_REST)));
  // A failed load is already said by the error line above.
  if (!groups.length && !a.failed) {
    const empty = !a.loaded ? "Loading history…"
      : a.q ? `No matches for “${a.q}”.`
        : `Nothing ${a.window === "today" ? "cleared today" : a.window === "week" ? "this week" : "in your history"}.`;
    box.child(div().id("activity-history-empty").p(12).text_size(ts.sub).text_color(t.muted).child(empty));
  }
  return box;
}

function renderFeed(v, t, { width = null, door = "you" } = {}) {
  const sc = semanticColors(t);
  const seg = v.activity.segment || "later";
  const feed = v_flex()
    .id("activity-feed")
    .min_h(0)
    .p(8)
    .gap(8)
    .overflow_y_scrollbar();
  if (width) feed.w(width).h_full().flex_none();
  else feed.w_full().flex_1();
  if (door === "agents") return feed.child(renderAgentsFeed(v, t, sc));
  feed.child(renderYouSectionBar(v, t));
  if (seg === "history") feed.child(renderHistoryPane(v, t, sc));
  else feed.child(renderLaterPane(v, t, sc));
  return feed;
}

/** A door's view: `door` "agents" (Fleet › Agents) or "you" (Later · History). layout "split" (Mission) or "stack" (drawer). */
export function renderActivityView(v, t, { layout = "split", door = "you" } = {}) {
  const place = door === "agents" ? "Agents" : "You";
  if (layout !== "split") return renderFeed(v, t, { door });
  // Below 560px: progressive single-column drill-in (Feed OR Detail + Back).
  if (isCompactMissionWidth(v.missionWidth)) {
    let wrap = v_flex()
      .id("activity-compact")
      .flex_1()
      .min_h(0)
      .w_full();
    if (typeof wrap.on_size_change === "function") {
      wrap = wrap.on_size_change((size, cx) => {
        const w = logicalPx(size?.width);
        if (w > 0 && w !== v.missionWidth) {
          v.missionWidth = w;
          cx.notify();
        }
      });
    }
    if (v.compactDrillOpen && v.detailCode && v.detailItem) {
      return wrap
        .child(
          renderCompactBackBar(v, t, {
            id: "activity-compact-back",
            label: `Back to ${place}`,
            code: v.detailCode,
            sysBtn: detailSysButton(v, t, v.detailItem, v.workspaces),
          }),
        )
        .child(
          v_flex()
            .id("activity-detail")
            .flex_1()
            .min_w(0)
            .min_h(0)
            .w_full()
            .child(renderDetailView(v, t, v.detailItem, { workspaces: v.workspaces, isParked: Boolean(v.detailItem.parked), embedded: true, compact: true })),
        );
    }
    return wrap.child(renderFeed(v, t, { door }));
  }
  const railW = missionRailWidth(v);
  const canvas = v_flex()
    .id("activity-detail")
    .flex_1()
    .min_w(0)
    .h_full()
    .min_h(0);
  // Detail scrolls its own body and pins its CTA bar; the placeholder sits in a padded canvas.
  if (!(v.detailCode && v.detailItem)) canvas.p(16).overflow_y_scrollbar();
  if (v.detailCode && v.detailItem) {
    const containerW = Number(v.missionWidth) > 0 ? v.missionWidth - railW - SPLITTER_PX : 0;
    canvas.child(renderDetailView(v, t, v.detailItem, { workspaces: v.workspaces, isParked: Boolean(v.detailItem.parked), embedded: true, containerW }));
  } else {
    canvas.child(
      v_flex()
        .size_full()
        .items_center()
        .justify_center()
        .gap(4)
        .child(div().text_size(typeScale().heading).font_semibold().text_color(t.foreground).child(`Pick something from ${place}`))
        .child(div().text_size(typeScale().body).text_color(t.muted).child("Its receipt and a Follow-up composer open here.")),
    );
  }
  let split = h_flex()
    .id("activity-split")
    .flex_1()
    .min_h(0)
    .w_full()
    .items_stretch();
  if (typeof split.on_size_change === "function") {
    split = split.on_size_change((size, cx) => {
      const w = logicalPx(size?.width);
      if (w > 0 && w !== v.missionWidth) {
        v.missionWidth = w;
        cx.notify();
      }
    });
  }
  return split
    .child(renderFeed(v, t, { width: railW, door }))
    .child(renderSplitHandle(v, t))
    .child(canvas);
}
