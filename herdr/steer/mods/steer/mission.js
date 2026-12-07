// Mission Control (role: "mission"): the full-screen `triage-steer` block of the Steer layout.
//
//   40px sub-header: Deck | Activity | Fleet | Machine (Issue #4; Settings only via the gear),
//   workspace pills (All · N + one per workspace with open cards, plus the active filter),
//   Newest/Oldest sort, connection dot + gear. No + Dump here: steer-tabs right above has it.
//   Deck view: 340px compact master list (68–76px rows + collapsible shelves) beside a flex_1
//   Card Detail canvas that follows the selection immediately.
//
// Live terminal peek: selecting a card resolves its (owner, target_agent) to a live agent via
// findAgentTarget(card, terminals()) and runs agent.focus once per change, so the layout's
// { "agent": "focused" } block (triage-agent) shows that agent beside the card. `t` toggles
// that column; Shift+Enter jumps to Coding Mode focused on the agent's pane. None of this ever
// runs inside render(): only from click/key handlers.

import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { layout, layoutOptions, notify, run, settings, spaces } from "herdr";
import { renderActivityView } from "./activity.js";
import {
  actionStepsCountLabel,
  alertSeverityInfo,
  isAlertItem,
  renderDetailView,
  renderSetupView,
  renderShelves,
} from "./cards.js";
import { buildFeedSummary } from "./steer_core.js";
import { findLayoutNode, stageSelectCommands } from "./steer_bus.js";
import { renderSystemSegment } from "./system.js";
import {
  actionButton,
  findAgentTarget,
  iconBtn,
  liveAgentCandidates,
  pill,
  relativeTime,
  runCommands,
  tint,
  workspaceLabel,
} from "./ui.js";

export const MISSION_VIEWS = Object.freeze([
  Object.freeze({ id: "deck", label: "Deck" }),
  Object.freeze({ id: "activity", label: "Activity" }),
  Object.freeze({ id: "fleet", label: "Fleet" }),
  Object.freeze({ id: "machine", label: "Machine" }),
]);
/** Views reachable without a tab: Settings opens from the gear only. */
export const MISSION_GEAR_VIEW = "settings";
export const SUBHEADER_PX = 40;
export const MASTER_RAIL_DEFAULT_PX = 264;
export const MASTER_RAIL_MIN_PX = 180;
export const MASTER_RAIL_MAX_PX = 440;
export const DETAIL_MIN_PX = 300;
export const SPLITTER_PX = 6;
export const MASTER_RAIL_PX = MASTER_RAIL_DEFAULT_PX;
export const RAIL_WIDTH_KEY = "steer:mission-rail-px";
export const ROW_MIN_PX = 68;
export const PEEK_BLOCK_ID = "triage-agent";
const SPLITTER_DBLCLICK_MS = 350;

/** Clamp the saved/dragged rail width and protect Detail from getting crushed on narrow windows. */
export function resolveRailWidth(preferredPx, containerPx = 0) {
  const raw = Number(preferredPx);
  let w = Number.isFinite(raw) && raw > 0 ? Math.round(raw) : MASTER_RAIL_DEFAULT_PX;
  w = Math.max(MASTER_RAIL_MIN_PX, Math.min(MASTER_RAIL_MAX_PX, w));
  const total = Number(containerPx);
  if (Number.isFinite(total) && total > 0) {
    const maxForDetail = Math.floor(total - DETAIL_MIN_PX - SPLITTER_PX);
    if (maxForDetail >= MASTER_RAIL_MIN_PX) w = Math.min(w, maxForDetail);
    else w = MASTER_RAIL_MIN_PX;
  }
  return w;
}

export function readSavedRailWidth() {
  try {
    if (typeof localStorage === "undefined") return MASTER_RAIL_DEFAULT_PX;
    const raw = localStorage.getItem(RAIL_WIDTH_KEY);
    const n = raw === null ? NaN : Number(raw);
    return Number.isFinite(n) && n >= MASTER_RAIL_MIN_PX ? resolveRailWidth(n) : MASTER_RAIL_DEFAULT_PX;
  } catch {
    return MASTER_RAIL_DEFAULT_PX;
  }
}

export function writeSavedRailWidth(px) {
  try {
    if (typeof localStorage !== "undefined") localStorage.setItem(RAIL_WIDTH_KEY, String(resolveRailWidth(px)));
  } catch {
    // Ignore storage failures.
  }
}

function pointerX(e) {
  const x = e?.position?.x ?? e?.window_position?.x ?? e?.x ?? e?.clientX;
  return typeof x === "number" && Number.isFinite(x) ? x : null;
}

/**
 * Draggable splitter handle between the left queue/feed rail and Detail canvas.
 * Uses GPUI window mouse listeners (per herdr-app-AGENTS.md), cancels cleanly if the
 * left button is released outside the window, persists on drag-end (never in render),
 * and resets to MASTER_RAIL_DEFAULT_PX on double-click.
 */
export function renderSplitHandle(v, t) {
  const dragging = Boolean(v.railDrag);
  let handle = h_flex()
    .id("mission-rail-splitter")
    .w(SPLITTER_PX)
    .h_full()
    .flex_none()
    .items_center()
    .justify_center()
    .bg(dragging ? tint(t.accent, "1c") : t.surface)
    .hover((s) => s.bg(tint(t.accent, "16")))
    .child(div().w(dragging ? 2 : 1).h_full().bg(dragging ? t.accent : t.border));
  if (typeof handle.cursor_col_resize === "function") handle = handle.cursor_col_resize();
  else handle = handle.cursor_pointer();
  if (typeof handle.on_mouse_down === "function") {
    handle = handle.on_mouse_down("left", (e, cx) => {
      if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
      const now = Date.now();
      const isDouble = Number(e?.click_count || 1) >= 2
        || (v.railSplitterLastDown && now - v.railSplitterLastDown <= SPLITTER_DBLCLICK_MS);
      v.railSplitterLastDown = isDouble ? 0 : now;
      if (isDouble) {
        v.railDrag = null;
        v.missionRailPx = MASTER_RAIL_DEFAULT_PX;
        writeSavedRailWidth(MASTER_RAIL_DEFAULT_PX);
        cx.notify();
        return;
      }
      const x = pointerX(e);
      if (x === null) return;
      const startW = resolveRailWidth(v.missionRailPx, v.missionWidth);
      v.railDrag = { startX: x, startW };
      cx.notify();
    });
  }
  if (typeof handle.on_window_mouse_move === "function") {
    handle = handle.on_window_mouse_move((e, cx) => {
      const drag = v.railDrag;
      if (!drag) return;
      // Cancel drag cleanly if release happened outside the window.
      if (e && "pressed_button" in e && e.pressed_button !== "left") {
        v.railDrag = null;
        writeSavedRailWidth(v.missionRailPx);
        cx.notify();
        return;
      }
      const x = pointerX(e);
      if (x === null) return;
      const zoom = Number(settings()?.zoom) || 1;
      const next = resolveRailWidth(drag.startW + (x - drag.startX) / zoom, v.missionWidth);
      if (next !== v.missionRailPx) {
        v.missionRailPx = next;
        cx.notify();
      }
    });
  }
  if (typeof handle.on_window_mouse_up === "function") {
    handle = handle.on_window_mouse_up("left", (_e, cx) => {
      if (!v.railDrag) return;
      v.railDrag = null;
      writeSavedRailWidth(v.missionRailPx);
      cx.notify();
    });
  }
  return handle;
}

export function isMissionView(id) {
  return MISSION_VIEWS.some((m) => m.id === id);
}

/** Items in display order: "newest" (default) or "oldest" by created_at; stable otherwise. */
export function sortItems(items, dir = "newest") {
  const list = Array.isArray(items) ? [...items] : [];
  if (dir !== "newest" && dir !== "oldest") return list;
  const ts = (i) => {
    const n = Date.parse(String(i?.created_at || ""));
    return Number.isFinite(n) ? n : 0;
  };
  return list
    .map((item, idx) => ({ item, idx }))
    .sort((a, b) => (dir === "newest" ? ts(b.item) - ts(a.item) : ts(a.item) - ts(b.item)) || a.idx - b.idx)
    .map((x) => x.item);
}

/** Compact master-list row model (Tier 1B in docs/DESIGN.md). */
export function compactRowModel(item, sc, workspaces = []) {
  const alert = isAlertItem(item);
  let kind = "DECISION";
  let color = sc.decision;
  let badgeBorder = tint(sc.decision, "50");
  let secondaryBadge = "";
  let railColor = null;
  let neutralBadge = false;
  if (alert) {
    const sev = alertSeverityInfo(item.alert_meta, sc);
    kind = sev.label;
    color = sev.color;
    badgeBorder = tint(sev.color, "55");
    secondaryBadge = "ALERT";
    railColor = sev.color;
  } else if (item.kind === "action") {
    kind = "ACTION";
    color = sc.action;
    badgeBorder = tint(sc.action, "66");
    railColor = sc.action;
  } else if (item.kind === "notice") {
    kind = "FYI";
    color = sc.fyi;
    badgeBorder = null;
    neutralBadge = true;
  } else if (item.urgency === "urgent") {
    railColor = sc.alertUrgent;
  }
  const hint = item.kind === "action" ? String(item.action_meta?.hint || "").trim() : "";
  const steps = item.kind === "action" ? actionStepsCountLabel(item) : "";
  const summary = String(item.feed_summary || buildFeedSummary(item) || "").trim();
  return {
    code: String(item.code || ""),
    owner: workspaceLabel(item.owner, workspaces),
    kind,
    hint,
    color,
    badgeBorder,
    secondaryBadge,
    railColor,
    neutralBadge,
    subject: String(item.subject || "(untitled)"),
    line3: item.kind === "action" && steps ? [steps, hint].filter(Boolean).join(" · ") : summary,
    age: relativeTime(item.created_at),
  };
}

/** The live agent terminal for a card, or null (space-only matches can't drive agent.focus). */
export function peekTargetFor(item, workspaces = []) {
  if (!item) return null;
  let spaceList = [];
  try {
    spaceList = spaces() || [];
  } catch {
    spaceList = [];
  }
  const target = findAgentTarget(item, liveAgentCandidates(), spaceList, workspaces);
  return target && target.kind === "pane" && target.terminal ? target : null;
}

/** Point the { agent: "focused" } peek at the card's agent: only when it changed. */
export function syncAgentPeek(v, item) {
  const target = peekTargetFor(item, v.workspaces);
  if (!target || target.terminal === v.peekTerminal) return false;
  v.peekTerminal = target.terminal;
  run("agent.focus", { terminal: target.terminal });
  return true;
}

/** `t`: show/hide the live terminal column (unless Settings > Look turned peek off). */
export function toggleTerminalPeek() {
  let opts = null;
  try {
    opts = layoutOptions();
  } catch {
    opts = null;
  }
  if (opts && opts.triage_terminal_peek === "off") {
    notify({ title: "Steer", body: "Terminal peek is off in Settings › Look.", level: "info", timeout: 2500 });
    return false;
  }
  let tree = null;
  try {
    tree = layout();
  } catch {
    tree = null;
  }
  if (!findLayoutNode(tree, PEEK_BLOCK_ID)) return false;
  run("layout.toggle", { id: PEEK_BLOCK_ID });
  return true;
}

/** Shift+Enter: leave Mission Control for Coding Mode, focused on the card's agent pane. */
export function enterCodingMode(v, item) {
  let tree = null;
  try {
    tree = layout();
  } catch {
    tree = null;
  }
  runCommands(stageSelectCommands(tree, "terminals"));
  const target = peekTargetFor(item, v.workspaces);
  if (target) run("pane.focus", { terminal: target.terminal });
  return Boolean(target);
}

function renderViewTabs(v, t) {
  return h_flex()
    .gap(2)
    .p(2)
    .rounded(7)
    .bg(t.raised)
    .flex_none()
    .children(
      MISSION_VIEWS.map((m) => {
        const active = v.missionView === m.id;
        return h_flex()
          .id(`mission-view-${m.id}`)
          .h(24)
          .px(9)
          .items_center()
          .rounded(5)
          .bg(active ? t.background : t.raised)
          .cursor_pointer()
          .hover((s) => s.bg(active ? t.background : (t.hover || t.selected)))
          .on_click((_e, cx) => v.setMissionView(m.id, cx))
          .child(div().text_size(11.5).font_semibold().text_color(active ? t.foreground : t.muted).child(m.label));
      }),
    );
}

/**
 * Sub-header pill keys: "all", then configured workspaces (in config order) and any other owner,
 * kept only while they have open cards. The active filter stays visible even at 0 so it can be
 * cleared, and 0-count pills never crowd the 40px bar.
 */
export function missionPillKeys(items, workspaces, activeOwner = "all") {
  const counts = new Map();
  for (const i of Array.isArray(items) ? items : []) {
    const own = String(i?.owner || "").toLowerCase();
    if (own) counts.set(own, (counts.get(own) || 0) + 1);
  }
  const configured = (Array.isArray(workspaces) ? workspaces : []).map((w) => String(w?.id || "").toLowerCase()).filter(Boolean);
  const active = String(activeOwner || "all").toLowerCase();
  const owners = [...new Set([...configured, ...counts.keys()])]
    .filter((key) => key !== "all" && ((counts.get(key) || 0) > 0 || key === active));
  if (active !== "all" && !owners.includes(active)) owners.push(active);
  return { keys: ["all", ...owners], counts };
}

function renderWorkspacePills(v, t) {
  const { keys, counts } = missionPillKeys(v.items, v.workspaces, v.activeOwner);
  return h_flex()
    .id("mission-pills")
    .flex_1()
    .min_w(0)
    .gap(4)
    .items_center()
    .overflow_x_scroll()
    .children(
      keys.map((key) => {
        const active = v.activeOwner === key;
        const n = key === "all" ? v.items.length : (counts.get(key) || 0);
        const label = key === "all" ? `All · ${n}` : `${workspaceLabel(key, v.workspaces)} · ${n}`;
        let txt = div().text_size(11).font_semibold().text_color(active ? t.accent : t.muted).child(label);
        if (typeof txt.whitespace_nowrap === "function") txt = txt.whitespace_nowrap();
        return h_flex()
          .id(`mission-pill-${key}`)
          .h(24)
          .px(8)
          .items_center()
          .rounded(99)
          .flex_none()
          .bg(active ? tint(t.accent, "24") : t.background)
          .border_1()
          .border_color(active ? t.accent : t.border)
          .opacity(n || active || key === "all" ? 1 : 0.6)
          .cursor_pointer()
          .on_click((_e, cx) => v.setOwnerFilter(key, cx))
          .child(txt);
      }),
    );
}

function renderConnection(v, t, sc, compact = false) {
  const color = v.error ? sc.alertUrgent : v.loading ? sc.alertWatch : (t.done || sc.alertResolved);
  const label = v.error ? "Offline" : v.loading ? "Syncing" : "Live";
  return h_flex()
    .id("mission-connection")
    .gap(5)
    .items_center()
    .flex_none()
    .child(div().size(7).rounded(99).bg(color))
    .when(!compact || Boolean(v.error), (el) => el.child(div().text_size(10.5).font_semibold().text_color(t.muted).child(label)));
}

export function renderSubHeader(v, t, sc) {
  const compact = Number(v.missionWidth) > 0 && Number(v.missionWidth) < 760;
  return h_flex()
    .id("mission-subheader")
    .w_full()
    .h(SUBHEADER_PX)
    .px(10)
    .gap(compact ? 6 : 8)
    .items_center()
    .bg(t.chrome || t.surface)
    .border_b(1)
    .border_color(t.border)
    .flex_none()
    .child(renderViewTabs(v, t))
    .child(renderWorkspacePills(v, t))
    .child(
      actionButton(t, {
        id: "mission-sort-btn",
        label: compact ? (v.sortDir === "oldest" ? "↑" : "↓") : (v.sortDir === "oldest" ? "Oldest ↑" : "Newest ↓"),
        variant: "subtle",
        onClick: (_e, cx) => v.toggleSort(cx),
      }),
    )
    .child(renderConnection(v, t, sc, compact))
    .child(
      iconBtn(t, {
        id: "mission-gear",
        icon: "gear",
        color: v.missionView === "settings" ? t.accent : t.muted,
        onClick: (_e, cx) => v.setMissionView("settings", cx),
      }),
    );
}

/**
 * One tight master-list row with instant 50ms Action vs Decision vs Alert vs FYI contrast:
 * - Action:   3px cobalt left rail + outlined cobalt ACTION pill + neutral hint pill
 * - Decision: clean border (no cobalt rail; crimson rail only if urgent) + teal DECISION pill
 * - Alert:    3px crimson/amber/green rail + URGENT/WATCH pill + neutral ALERT pill
 * - FYI:      clean border + quiet neutral FYI pill
 */
export function renderCompactRow(v, t, sc, item, idx, selected) {
  const m = compactRowModel(item, sc, v.workspaces);
  const selAccent = m.railColor || m.color || t.accent;
  return h_flex()
    .id(`mission-row-${m.code}`)
    .w_full()
    .min_h(ROW_MIN_PX)
    .items_stretch()
    .rounded(8)
    .bg(selected ? tint(selAccent, "16") : t.background)
    .border_1()
    .border_color(selected ? selAccent : t.border)
    .cursor_pointer()
    .hover((s) => s.bg(selected ? tint(selAccent, "22") : (t.hover || t.raised)))
    .on_click((_e, cx) => v.selectIndex(idx, cx))
    .when(Boolean(m.railColor), (el) => el.child(div().id(`mission-row-rail-${m.code}`).w(3).rounded(2).bg(m.railColor).flex_none()))
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .px(9)
        .py(7)
        .gap(4)
        .child(
          h_flex()
            .gap(5)
            .items_center()
            .child(
              pill(t, m.kind, {
                fg: m.color,
                bg: m.neutralBadge ? t.raised : tint(m.color, "20"),
                border: m.badgeBorder,
                size: 9.5,
              }),
            )
            .when(Boolean(m.secondaryBadge), (el) => el.child(pill(t, m.secondaryBadge, { fg: t.muted, bg: t.raised, size: 9.5 })))
            .child(div().text_size(11).font_semibold().text_color(t.foreground).truncate().child(m.owner))
            .when(Boolean(m.hint), (el) => el.child(pill(t, m.hint, { fg: t.muted, bg: t.raised, size: 9.5 })))
            .child(div().flex_1())
            .child(div().text_size(10).text_color(t.dim || t.muted).flex_none().child(m.age)),
        )
        .child(div().text_size(12).font_semibold().text_color(t.foreground).truncate().child(m.subject))
        .when(Boolean(m.line3), (el) => el.child(div().text_size(11).text_color(t.muted).truncate().child(m.line3))),
    );
}

function renderEmptyCanvas(t, title, body) {
  return v_flex()
    .size_full()
    .items_center()
    .justify_center()
    .gap(4)
    .child(div().text_size(13).font_semibold().text_color(t.foreground).child(title))
    .child(div().text_size(11.5).text_color(t.muted).child(body));
}

function renderColdStartSkeleton(t, count = 3) {
  const rows = [];
  for (let i = 0; i < count; i += 1) {
    rows.push(
      v_flex()
        .id(`skeleton-row-${i}`)
        .w_full()
        .p(10)
        .gap(6)
        .rounded(8)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(
          h_flex()
            .gap(6)
            .items_center()
            .child(div().w(52).h(12).rounded(4).bg(t.raised))
            .child(div().w(68).h(10).rounded(4).bg(t.raised)),
        )
        .child(div().w_full().h(13).rounded(4).bg(t.raised))
        .child(div().w(140).h(10).rounded(4).bg(t.raised)),
    );
  }
  return v_flex().id("steer-skeleton").w_full().gap(6).children(rows);
}

function renderDeckView(v, t, sc) {
  const list = v.visibleItems();
  const railW = resolveRailWidth(v.missionRailPx, v.missionWidth);
  const rail = v_flex()
    .id("mission-rail")
    .w(railW)
    .h_full()
    .min_h(0)
    .flex_none()
    .p(8)
    .gap(6)
    .overflow_y_scrollbar()
    .track_scroll(v.scrollHandle);
  if (!v.hasLoadedOnce && v.loading && !list.length) {
    rail.child(renderColdStartSkeleton(t, 3));
  } else if (list.length) {
    rail.children(list.map((item, idx) => renderCompactRow(v, t, sc, item, idx, idx === v.selectedIdx && (!v.detailCode || v.detailCode === item.code))));
  } else {
    rail.child(
      v_flex()
        .p(12)
        .gap(3)
        .rounded(8)
        .bg(t.background)
        .border_1()
        .border_color(t.border)
        .child(div().text_size(12.5).font_semibold().text_color(t.foreground).child("All clear"))
        .child(div().text_size(11).text_color(t.muted).child("Nothing open in this view.")),
    );
  }
  const shelves = renderShelves(v, t, {
    parkedActions: v.parkedActions,
    waiting: v.waiting,
    snoozed: v.snoozed,
    workspaces: v.workspaces,
  });
  if (shelves) rail.child(shelves);

  const canvas = v_flex()
    .id("mission-detail")
    .flex_1()
    .min_w(0)
    .h_full()
    .min_h(0);
  const item = v.missionDetailItem();
  // Detail scrolls its own body and pins its CTA bar; the empty states scroll in a padded canvas.
  if (!item) canvas.p(14).overflow_y_scrollbar();
  if (item) {
    const isParked = Boolean(item.parked || v.parkedActions.some((p) => p.code === item.code));
    canvas.child(renderDetailView(v, t, item, { workspaces: v.workspaces, isParked, embedded: true }));
  } else if (!v.hasLoadedOnce && v.loading) {
    canvas.child(renderColdStartSkeleton(t, 2));
  } else if (!v.items.length && v.activeOwner === "all") {
    canvas.child(v.renderEmptyState(t));
  } else {
    canvas.child(renderEmptyCanvas(t, "Select a card", "j / k to move · t to peek at the agent · Shift+Enter to code"));
  }
  let split = h_flex().id("mission-deck").flex_1().min_h(0).w_full().items_stretch();
  if (typeof split.on_size_change === "function") {
    split = split.on_size_change((size, cx) => {
      const zoom = Number(settings()?.zoom) || 1;
      const w = Math.round((Number(size?.width) || 0) / zoom);
      if (w > 0 && w !== v.missionWidth) {
        v.missionWidth = w;
        cx.notify();
      }
    });
  }
  return split.child(rail).child(renderSplitHandle(v, t)).child(canvas);
}

/** The whole Mission Control view (below the undo/error bars main.js adds). */
export function renderMissionBody(v, t, sc) {
  if (v.missionView === "activity") return renderActivityView(v, t, { layout: "split" });
  if (v.missionView === "fleet" || v.missionView === "machine") {
    return v_flex()
      .id("mission-system")
      .flex_1()
      .min_h(0)
      .w_full()
      .p(12)
      .overflow_y_scrollbar()
      .on_size_change((size, cx) => {
        // Layout px (window px ÷ zoom) pick 3 or 4 Machine tile columns; handlers only, never render().
        const zoom = Number(settings()?.zoom) || 1;
        const w = Math.round((Number(size?.width) || 0) / zoom);
        if (w !== v.system.width) {
          v.system.width = w;
          cx.notify();
        }
      })
      .child(renderSystemSegment(v, t, { surface: "mission", segment: v.missionView }));
  }
  if (v.missionView === "settings") {
    return v_flex()
      .id("mission-settings")
      .flex_1()
      .min_h(0)
      .w_full()
      .p(14)
      .gap(10)
      .overflow_y_scrollbar()
      .child(div().max_w(560).w_full().child(renderSetupView(v, t)))
      .child(
        div()
          .text_size(11)
          .text_color(t.muted)
          .child(`Polls every ${Math.round((v.pollMs || 8000) / 1000)}s while this view is on screen; System refreshes every 45s while open.`),
      );
  }
  return renderDeckView(v, t, sc);
}

