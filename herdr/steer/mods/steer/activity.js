// Unified Activity view (HS228 / v0.4.0 parity): Working | Later | History.
//
//   Working — agents we are waiting on (workspace groups, Catch me up, All | Active | Acked
//             filter, clean single-line status, Nudge with 6s deferred Undo, Hide)
//   Later   — parked My Actions (cobalt rail, To deck) + Snoozed cards (Wake)
//   History — paginated GET /api/recent?offset=&limit=25&owner=&kind= with kind & workspace
//             filters, daily cleared stats, and Load more
//
// Mission Control shows the feed as a resizable left rail (shared splitter with Deck) beside
// the Detail canvas ("split"); the drawer shows the feed alone and Detail replaces it ("stack").

import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { settings } from "herdr";
import { actionStepsCountLabel, renderDetailView } from "./cards.js";
import { SPLITTER_PX, isCompactMissionWidth, missionRailWidth, renderCompactBackBar, renderSplitHandle } from "./mission.js";
import {
  ACTIVITY_KINDS,
  catchupButtonState,
  groupWaitingByOwner,
  isSystemOwner,
  mergeRecentPage,
  orderWorkspaces,
  providerMark,
  recentQuery,
  stripWirePrefix,
} from "./steer_core.js";
import { renderSetupRow } from "./prompts.js";
import {
  actionButton, formatWakeTime, iconEl, logicalPx, ownerBadge, pill, providerMarkEl, relativeTime, semanticColors, tint, typeScale,
  workspaceLabel,
} from "./ui.js";

export const ACTIVITY_SEGMENTS = Object.freeze([
  Object.freeze({ id: "working", label: "Working" }),
  Object.freeze({ id: "later", label: "Later" }),
  Object.freeze({ id: "history", label: "History" }),
]);

export const WORKING_FILTERS = Object.freeze([
  Object.freeze({ id: "all", label: "All" }),
  Object.freeze({ id: "active", label: "Working" }),
  Object.freeze({ id: "acked", label: "Acked" }),
]);

const DUMP_SUBJECT_SENTINEL = "Thought dump";

export function newActivityState() {
  return {
    segment: "history",
    segmentPicked: false,
    workingFilter: "all",
    kind: "all",
    owner: "all",
    items: [],
    total: 0,
    hasMore: false,
    nextOffset: 0,
    loading: false,
    loaded: false,
    error: "",
    seq: 0,
  };
}

/** Counts across Working, Later (parked + snoozed), and History (cleared today). */
export function activityCounts(v) {
  const waiting = Array.isArray(v?.waiting) ? v.waiting : [];
  const parked = Array.isArray(v?.parkedActions) ? v.parkedActions.length : 0;
  const snoozed = Array.isArray(v?.snoozed) ? v.snoozed.length : 0;
  const today = Number(v?.recentStats?.cleared_today || 0);
  return {
    working: waiting.length,
    live: waiting.filter((w) => w && w.active_working_since).length,
    acked: waiting.filter((w) => w && w.waiting_ack && typeof w.waiting_ack.status === "string" && w.waiting_ack.status.trim()).length,
    parked,
    snoozed,
    later: parked + snoozed,
    today,
  };
}

/** Smart default segment on Desktop: Working when agents are active on replies, else History (Later is 1 click away). */
export function defaultActivitySegment(v) {
  const c = activityCounts(v);
  if (c.working > 0) return "working";
  return "history";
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

/** Switch Activity segment ("working" | "later" | "history") from a handler. */
export function setActivitySegment(v, seg, cx, { explicit = true } = {}) {
  const next = ACTIVITY_SEGMENTS.some((s) => s.id === seg) ? seg : defaultActivitySegment(v);
  v.activity.segment = next;
  if (explicit) v.activity.segmentPicked = true;
  if (next === "history" && !v.activity.loaded && !v.activity.loading) {
    loadActivity(v, cx);
    return;
  }
  cx.notify();
}

export function setWorkingFilter(v, filter, cx) {
  if (!WORKING_FILTERS.some((f) => f.id === filter)) return;
  v.activity.workingFilter = filter;
  cx.notify();
}

/** Fetch the first page (or the next one with append) for the current History filters. */
export function loadActivity(v, cx, { append = false } = {}) {
  const api = v.client();
  const a = v.activity;
  if (!api || a.loading) return false;
  if (!a.segmentPicked && !append) {
    a.segment = defaultActivitySegment(v);
  }
  const seq = ++a.seq;
  a.loading = true;
  a.error = "";
  cx.notify();
  const q = recentQuery({ offset: append ? a.nextOffset : 0, owner: a.owner, kind: a.kind });
  cx.spawn(async (cx) => {
    try {
      const page = await api.getRecent(q);
      if (v.closed || seq !== a.seq) return;
      const merged = mergeRecentPage({ items: a.items }, page, { append });
      a.items = merged.items;
      a.total = merged.total;
      a.hasMore = merged.hasMore;
      a.nextOffset = merged.nextOffset;
      a.loaded = true;
      if (page?.stats && typeof page.stats === "object") v.recentStats = page.stats;
    } catch (err) {
      if (v.closed || seq !== a.seq) return;
      a.error = err?.message || "Could not load activity.";
    } finally {
      if (!v.closed && seq === a.seq) {
        a.loading = false;
        cx.notify();
      }
    }
  });
  return true;
}

export function setActivityFilter(v, { kind = null, owner = null }, cx) {
  const a = v.activity;
  if (kind !== null && ACTIVITY_KINDS.some((k) => k.id === kind)) a.kind = kind;
  if (owner !== null) a.owner = owner === "all" ? "all" : String(owner || "all").toLowerCase();
  a.segment = "history";
  a.segmentPicked = true;
  a.items = [];
  a.nextOffset = 0;
  a.hasMore = false;
  a.loading = false;
  loadActivity(v, cx);
}

function rowKindLabel(r) {
  if (r.kind === "dump") return "DUMP";
  if (r.kind === "action") return "ACTION";
  if (r.kind === "notice") return "FYI";
  return "DECISION";
}

function filterChip(t, id, label, active, onClick, { mark = false } = {}) {
  let txt = div().text_size(typeScale().pill).font_semibold().text_color(active ? t.foreground : t.muted).child(label);
  if (typeof txt.whitespace_nowrap === "function") txt = txt.whitespace_nowrap();
  return h_flex()
    .id(id)
    .h(22)
    .px(8)
    .gap(3)
    .items_center()
    .rounded(999)
    .flex_none()
    .bg(active ? tint(t.foreground, "1f") : t.raised)
    .cursor_pointer()
    .on_click(onClick)
    .when(mark, (el) => el.child(iconEl("terminal", Math.round(typeScale().pill), active ? t.foreground : t.muted)))
    .child(txt);
}

function renderSegmentBar(v, t, sc) {
  const c = activityCounts(v);
  const seg = v.activity.segment || defaultActivitySegment(v);
  const countFor = (id) => (id === "working" ? c.working : id === "later" ? c.later : c.today);
  return h_flex()
    .id("activity-seg-bar")
    .w_full()
    .gap(2)
    .p(2)
    .rounded(6)
    .bg(t.raised)
    .flex_none()
    .children(
      ACTIVITY_SEGMENTS.map((s) => {
        const active = seg === s.id;
        const n = countFor(s.id);
        return h_flex()
          .id(`activity-seg-${s.id}`)
          .flex_1()
          .h(26)
          .gap(4)
          .items_center()
          .justify_center()
          .rounded(6)
          .bg(active ? t.background : t.raised)
          .cursor_pointer()
          .hover((st) => st.bg(active ? t.background : (t.hover || t.selected)))
          .on_click((_e, cx) => setActivitySegment(v, s.id, cx, { explicit: true }))
          .when(s.id === "working" && c.working > 0, (el) => el.child(div().size(6).rounded(999).bg(sc.rec)))
          .child(div().text_size(typeScale().sub).font_semibold().text_color(active ? t.foreground : t.muted).child(s.label))
          .when(n > 0, (el) => el.child(div().text_size(typeScale().pill).font_semibold().text_color(active ? t.foreground : (t.dim || t.muted)).child(String(n))));
      }),
    );
}

/** True when any team is known: Pulse rows, or fleet / pulse in the last System payload. */
export function hasAnyTeam(v) {
  const pulse = Array.isArray(v?.dailyPulse) ? v.dailyPulse : (Array.isArray(v?.dailyPulse?.teams) ? v.dailyPulse.teams : []);
  if (pulse.length) return true;
  const data = v?.system?.data;
  if (!data || typeof data !== "object") return false;
  return (Array.isArray(data.fleet) && data.fleet.length > 0) || (Array.isArray(data.pulse) && data.pulse.length > 0);
}

/* ---- Working pane (Working with agents + All/Working/Acked filter) ---- */

function renderWorkingPane(v, t, sc) {
  const allWaiting = Array.isArray(v.waiting) ? v.waiting : [];
  const filter = v.activity.workingFilter || "all";
  const filtered = filterWorkingItems(allWaiting, filter);
  const box = v_flex().id("activity-pane-working").w_full().gap(8);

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

  if (!filtered.length) {
    box.child(
      div()
        .p(12)
        .text_size(typeScale().sub)
        .text_color(t.muted)
        .child(allWaiting.length ? "No matching agents in this filter." : "No agents working on replies right now."),
    );
    // Nothing working and no team has ever reported: offer the 1-click teams setup.
    const row = !allWaiting.length && !hasAnyTeam(v) ? renderSetupRow(v, t, "teams", "activity-working-empty") : null;
    return row ? box.child(h_flex().px(12).w_full().child(row)) : box;
  }

  const groups = groupWaitingByOwner(filtered, { workspaces: v.workspaces || [] });
  for (const g of groups) {
    const st = catchupButtonState(g.owner, v.catchupCooldowns);
    const busy = v.catchupBusy === g.owner;
    box.child(
      h_flex()
        .w_full()
        .items_center()
        .justify_between()
        .gap(8)
        .pt(2)
        .child(ownerBadge(t, g.owner, v.workspaces, { size: typeScale().pill, upper: true, suffix: ` · ${g.items.length}` }))
        .child(
          actionButton(t, {
            id: `activity-catchup-${g.owner}`,
            label: busy ? "Asking…" : st.label,
            variant: st.cooling ? "secondary" : "subtle",
            activeColor: sc.decision,
            disabled: st.cooling || busy,
            onClick: (_e, cx) => v.requestWorkspaceCatchup(g.owner, cx),
          }),
        ),
    );

    for (const w of g.items) {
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
        age ? `${isDump ? "Sent" : "Replied"} ${age}` : "",
        isWorking ? "● Working" : "",
        showNudged ? `Nudged ${relativeTime(w.last_nudged_at)}` : "",
      ].filter(Boolean);
      const preview = isDump
        ? String(w.summary || "").replace(/\s+/g, " ").trim().slice(0, 110)
        : stripWirePrefix(w.reply_text || "");
      const nudged = Boolean(v.nudgePending?.has(w.code)) || Boolean(w.nudge_cooldown_until && Date.parse(w.nudge_cooldown_until) > Date.now());

      box.child(
        v_flex()
          .id(`activity-working-row-${w.code}`)
          .w_full()
          .p(8)
          .gap(4)
          .rounded(10)
          .bg(selected ? t.raised : t.background)
          .border_1()
          .border_color(selected ? sc.selection : t.border)
          .cursor_pointer()
          .hover((s) => s.bg(selected ? t.raised : (t.hover || t.raised)))
          .on_click((_e, cx) => v.openDetail(w.code, cx))
          .when(metaBits.length > 0, (el) =>
            el.child(div().text_size(typeScale().pill).text_color(isWorking ? sc.rec : (t.dim || t.muted)).truncate().child(metaBits.join(" · "))),
          )
          .child(div().text_size(typeScale().cardTitle).font_semibold().text_color(t.foreground).truncate().child(title))
          .when(Boolean(ackStatus), (el) =>
            el.child(
              h_flex()
                .id(`activity-ack-${w.code}`)
                .gap(4)
                .items_center()
                .min_w(0)
                // One mark: who is doing the work (ack provider, else review target, else the card's writer).
                .children([providerMarkEl(providerMark({ provider: w.provider }), sc.alertWatch)].filter(Boolean))
                .child(div().min_w(0).text_size(typeScale().sub).text_color(sc.alertWatch).truncate().child(ackAgo ? `${ackStatus} · ${ackAgo}` : ackStatus)),
            ),
          )
          .when(Boolean(liveLabel), (el) =>
            el.child(div().text_size(typeScale().sub).text_color(sc.rec).truncate().child(liveLabel)),
          )
          .when(Boolean(preview), (el) =>
            el.child(div().text_size(typeScale().sub).text_color(t.muted).truncate().child(preview)),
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
                    variant: "secondary",
                    disabled: nudged || v.busyCode === w.code,
                    onClick: (_e, cx) => v.handleNudgeWaiting(w.code, cx),
                  }),
                ),
              )
              .child(
                actionButton(t, {
                  id: `activity-hide-${w.code}`,
                  label: "Hide",
                  variant: "subtle",
                  disabled: v.busyCode === w.code,
                  onClick: (_e, cx) => v.handleDismissWaiting(w.code, cx),
                }),
              ),
          ),
      );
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
    box.child(div().text_size(ts.pill).font_semibold().text_color(sc.action).child(`MY ACTIONS · ${parked.length}`));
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
                  variant: "subtle",
                  activeColor: sc.action,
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
              disabled: v.busyCode === r.code,
              onClick: (_e, cx) => v.handleUnsnooze(r, cx),
            }),
          ),
      );
    }
  }
  return box;
}

/* ---- History pane (paginated /api/recent) ---- */

function renderHistoryFilters(v, t) {
  const a = v.activity;
  // All · System (pinned; owner=<id> matches all its history) · businesses in config order.
  const { system, rest } = orderWorkspaces(v.workspaces || []);
  const owners = ["all", ...[...(system ? [system] : []), ...rest].map((w) => String(w?.id || "").toLowerCase()).filter(Boolean)];
  return v_flex()
    .w_full()
    .gap(4)
    .flex_none()
    .child(
      h_flex().gap(4).flex_wrap().children(
        ACTIVITY_KINDS.map((k) => filterChip(t, `activity-kind-${k.id}`, k.label, a.kind === k.id, (_e, cx) => setActivityFilter(v, { kind: k.id }, cx))),
      ),
    )
    .child(
      h_flex().gap(4).flex_wrap().children(
        owners.map((o) => filterChip(
          t,
          `activity-owner-${o}`,
          o === "all" ? "All" : workspaceLabel(o, v.workspaces),
          a.owner === o,
          (_e, cx) => setActivityFilter(v, { owner: o }, cx),
          { mark: isSystemOwner(o, v.workspaces) },
        )),
      ),
    );
}

export function renderActivityRow(v, t, r) {
  const ts = typeScale();
  const sc = semanticColors(t);
  const selected = v.detailCode === r.code;
  const reply = stripWirePrefix(r.reply_text || "");
  const line = reply ? `You: ${reply}` : String(r.summary || "");
  const age = relativeTime(r.resolved_at) || String(r.status || "");
  const isAction = r.kind === "action";
  const isDump = r.kind === "dump";
  const isNotice = r.kind === "notice";
  const badgeColor = isAction ? sc.action : (isDump || isNotice) ? t.muted : sc.decision;
  const railColor = isAction ? sc.action : null;
  return h_flex()
    .id(`activity-row-${r.code}`)
    .w_full()
    .items_stretch()
    .rounded(10)
    .bg(selected ? t.raised : t.background)
    .border_1()
    .border_color(selected ? sc.selection : t.border)
    .cursor_pointer()
    .hover((s) => s.bg(selected ? t.raised : (t.hover || t.raised)))
    .on_click((_e, cx) => v.openDetail(r.code, cx))
    .when(Boolean(railColor), (el) => el.child(div().w(3).rounded(2).bg(railColor).flex_none()))
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .px(8)
        .py(8)
        .gap(2)
        .child(
          h_flex()
            .gap(8)
            .items_center()
            .child(div().text_size(ts.pill).font_semibold().text_color(badgeColor).child(rowKindLabel(r)))
            .child(ownerBadge(t, r.owner, v.workspaces, { size: ts.sub, color: t.foreground }))
            .child(div().text_size(ts.pill).text_color(t.dim || t.muted).flex_none().child(String(r.code || "")))
            .child(div().flex_1())
            .child(div().text_size(ts.pill).text_color(t.dim || t.muted).flex_none().child(age)),
        )
        .child(div().text_size(ts.cardTitle).font_semibold().text_color(t.foreground).truncate().child(activityRowTitle(r)))
        .when(Boolean(line), (el) => el.child(div().text_size(ts.sub).text_color(t.muted).truncate().child(line))),
    );
}

function renderHistoryPane(v, t, sc) {
  const ts = typeScale();
  const a = v.activity;
  const box = v_flex().id("activity-pane-history").w_full().gap(8);
  const st = v.recentStats;
  if (st && typeof st === "object") {
    const ct = Number(st.cleared_today || 0);
    const decT = Number(st.decisions_today || 0);
    const dumpT = Number(st.dumps_today || 0);
    const allT = Number(st.total_recent || a.total || a.items.length);
    box.child(
      div()
        .id("activity-stats")
        .text_size(ts.pill)
        .text_color(t.muted)
        .child(`${ct} cleared today (${decT} decisions · ${dumpT} notes) · ${allT} all-time`),
    );
  }
  box.child(renderHistoryFilters(v, t));
  if (a.error) box.child(div().text_size(ts.sub).text_color(sc.alertUrgent).child(a.error));
  if (a.items.length) {
    box.children(a.items.map((r) => renderActivityRow(v, t, r)));
  } else if (!a.loading) {
    box.child(div().p(12).text_size(ts.sub).text_color(t.muted).child(a.loaded ? "No matching activity yet." : "Loading activity…"));
  }
  if (a.hasMore) {
    const remaining = Math.max(0, a.total - a.items.length);
    box.child(
      actionButton(t, {
        id: "activity-load-more",
        label: a.loading ? "Loading…" : `Load more (${remaining} remaining)`,
        variant: "secondary",
        disabled: a.loading,
        onClick: (_e, cx) => loadActivity(v, cx, { append: true }),
      }),
    );
  }
  return box;
}

function renderFeed(v, t, { width = null } = {}) {
  const sc = semanticColors(t);
  const seg = v.activity.segment || defaultActivitySegment(v);
  const feed = v_flex()
    .id("activity-feed")
    .min_h(0)
    .p(8)
    .gap(8)
    .overflow_y_scrollbar();
  if (width) feed.w(width).h_full().flex_none();
  else feed.w_full().flex_1();
  feed.child(renderSegmentBar(v, t, sc));
  if (seg === "working") feed.child(renderWorkingPane(v, t, sc));
  else if (seg === "later") feed.child(renderLaterPane(v, t, sc));
  else feed.child(renderHistoryPane(v, t, sc));
  return feed;
}

/** Activity view. layout "split" (Mission Control) or "stack" (drawer). */
export function renderActivityView(v, t, { layout = "split" } = {}) {
  if (layout !== "split") return renderFeed(v, t);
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
        .child(renderCompactBackBar(v, t, { id: "activity-compact-back", label: "Back to Activity", code: v.detailCode }))
        .child(
          v_flex()
            .id("activity-detail")
            .flex_1()
            .min_w(0)
            .min_h(0)
            .w_full()
            .child(renderDetailView(v, t, v.detailItem, { workspaces: v.workspaces, isParked: Boolean(v.detailItem.parked), embedded: true })),
        );
    }
    return wrap.child(renderFeed(v, t));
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
        .child(div().text_size(typeScale().heading).font_semibold().text_color(t.foreground).child("Pick something from Activity"))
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
    .child(renderFeed(v, t, { width: railW }))
    .child(renderSplitHandle(v, t))
    .child(canvas);
}
