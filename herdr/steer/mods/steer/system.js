// System = Live | Playbooks: GET /api/system (?refresh=1 on manual Refresh), at parity with the PWA
// System sheet.
//
//   Live      — "is everything ok right now?": a 2-column vitals band (the primary Capacity pool with
//               its tank + Mem / Disk / Swap / Load slim meters; a click on either column expands the
//               full Capacity / Host tiles), Needs you only while something alerts (fleet + machine
//               one priority-ordered accordion with named actions and a header bulk audit),
//               ONE Teams hairline list (active teams first with N agents + Catch me up, standby
//               muted beneath; click a team to expand its live roles + idle drawer), and a quiet
//               1-line Watchers · Steer service · Other boxes footer that opens on its own when any
//               of them warns. Older servers without tiles[] get the legacy Pools + Host Vitals.
//   Playbooks — "what runs, and when?": Scheduled / On demand filter toggles (none = all), Steer
//               presets pinned on top, then one group per workspace mixing its on-demand playbooks
//               (Catch Up) and scheduled routines (routines.js). A row opens the Routine Inspector
//               in place of the Playbooks view.
//
// Mission Control lays Live out in 1 column below 520px, else 2 (vitals · needs · infra | teams);
// expanded tiles use tileGridColumns for their column so no tile drops under ~140px. The drawer
// shows one segment at a time, picked by the top bar's job bar (no bottom bar). Empty slots offer a
// 1-click setup row and warn / crit rows an `Audit & propose fix` button (prompts.js); healthy
// surfaces add nothing. Legacy sys-* ids survive where the element still exists. Every color comes
// from theme(). render() is pure: tile toggles, filters and segment switches happen in handlers.

import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { run } from "herdr";
import {
  providerMark,
  DEFAULT_STALL_REASON,
  alertWorkspace,
  catchupButtonState,
  cleanContextRef,
  collectActiveAlerts,
  fleetByTeam,
  fleetStripSummary,
  focusPipelineState,
  hostReadingAge,
  focusSetAgeText,
  incidentWatchLine,
  liveInfraSummary,
  liveVitals,
  machineStripParts,
  machineStripSummary,
  machineTileGroups,
  meterLevel,
  needsYouModel,
  auditAllNeedsPrompt,
  normalizeTileAction,
  playbookGroups,
  playbookPresetsVisible,
  poolRow,
  prepareIdleAgents,
  pulseSummaryLine,
  routineTrigger,
  scopeAlerts,
  storedCardCode,
  SYSTEM_SEGMENTS,
  systemLandingSegment,
  systemSegmentFromView,
  tileGridColumns,
  waitingPill,
} from "./steer_core.js";
import {
  actionButton,
  chip,
  ditherCell,
  ditherStep,
  findAgentTarget,
  iconEl,
  METER_H_PX,
  liveAgentCandidates,
  openExternalUrl,
  pill,
  relativeTime,
  safeHttpUrl,
  semanticColors,
  squareDot,
  tint,
  typeScale,
  ownerBadge,
  providerMarkEl,
  workspaceLabel,
} from "./ui.js";
import { presetViews, renderPlaybookRows, renderRoutineInspector, systemRoutines } from "./routines.js";
import { renderAuditButton, renderSetupRow } from "./prompts.js";

/** Empty tile groups that a 1-click setup prompt can fill (group id → SETUP_PROMPTS slug). */
const GROUP_SETUP_SLUGS = Object.freeze({ other: "other_boxes", watchers: "watchers" });
const GROUP_EMPTY_TEXT = Object.freeze({ other: "No other boxes reporting yet.", watchers: "No watchers reporting yet." });

export const METER_SEGMENTS = 20;

export { SYSTEM_SEGMENTS };

/** "live" | "playbooks" for any accepted name (legacy fleet → live, machine → playbooks), else "". */
export function systemSegmentOf(raw) {
  return systemSegmentFromView(raw);
}

export function newSystemState() {
  return {
    data: null,
    loading: false,
    error: "",
    seq: 0,
    openIdle: new Set(),
    inactiveOpen: false,
    collectedAt: "",
    // Issue #4: the shown segment, the operator's last explicit pick, and whether the next payload
    // may still move a smart ("system" alias) landing to the alerting job.
    segment: "live",
    lastSegment: "",
    autoLand: false,
    openTiles: new Set(),
    needsFocus: new Map(),
    // Playbooks filter toggles: none (or both) pressed = everything.
    playbookFilter: { scheduled: false, onDemand: false },
    width: 0,
    // Routine Inspector ({ owner, id, seq, routine, loading, error, detail }) and in-flight preset
    // patches (id -> {enabled?, slot?}); presetsSeq = the System poll a preset PUT response is newer than.
    inspector: null,
    inspectorSeq: 0,
    presetPending: new Map(),
    presetsSeq: 0,
    manualRefreshState: "idle",
    manualRefreshSeq: 0,
    // Live › Needs you: the stuck-deliveries list is folded until tapped; per-id in-flight keys.
    deliveryBusy: new Set(),
    // HS622: the last /api/system load failed, and the host age the last clock repaint announced ("" = fresh).
    failed: false,
    hostAgeNotified: "",
  };
}

/** HS622: the Live host reading's freshness ({ stale, ageSec, text }) from the last payload and fetch outcome. */
export function liveHostAge(v, nowMs = Date.now()) {
  return hostReadingAge(v.system.data, nowMs, { failed: v.system.failed === true });
}

/**
 * HS622: called from the poller's timer, independent of any request. A held, skipped or hanging /api/system
 * poll still ages the reading: once the shown host age changes (it goes stale past 120s, or its minute count
 * moves) the view re-renders, so old numbers never outlive the limit. Never fetches.
 */
export function hostAgeTick(v, cx, nowMs = Date.now()) {
  const s = v.system;
  if (v.closed || !s || !s.data) return false;
  const text = liveHostAge(v, nowMs).text;
  if (text === s.hostAgeNotified) return false;
  s.hostAgeNotified = text;
  cx.notify();
  return true;
}

/** A stale host reading shows no old numbers in the expanded Host tiles either: dashes, unknown, no bar. */
function blankHostGroup(g) {
  return { ...g, tiles: g.tiles.map((x) => ({ ...x, value: "—", unit: "", pct: null, pace_pct: null, level: "unknown", detail: "", more: [], vital: "", subvalue: "", segments: null })) };
}

/** Smart landing for the "system" alias: the alerting job, else the last explicit pick, else Live. */
export function landSystemSegment(v) {
  const s = v.system;
  return systemLandingSegment(s.data, s.lastSegment);
}

/** Fetch /api/system; `refresh` forces a fresh server-side collection (?refresh=1). */
export function loadSystem(v, cx, { refresh = false } = {}) {
  const api = v.client();
  const s = v.system;
  if (!api || s.loading || (refresh && s.manualRefreshState === "loading")) return false;
  const seq = ++s.seq;
  s.loading = true;
  const mSeq = refresh ? ++s.manualRefreshSeq : s.manualRefreshSeq;
  const startedMs = refresh ? Date.now() : 0;
  if (refresh) s.manualRefreshState = "loading";
  cx.notify();
  cx.spawn(async (cx) => {
    let ok = false;
    try {
      const data = await api.getSystem({ refresh });
      if (v.closed || seq !== s.seq) return;
      const prev = s.data;
      s.data = data && typeof data === "object" ? data : null;
      // A preset PUT answered after this poll started: keep its newer preset list.
      if (s.data && seq <= s.presetsSeq && Array.isArray(prev?.routine_presets)) {
        s.data = { ...s.data, routine_presets: prev.routine_presets, routine_preset_slots: prev.routine_preset_slots };
      }
      const needsRows = needsYouModel(s.data).rows;
      const needsKeys = new Set(needsRows.map(r => r.key));
      for (const r of needsRows) if (!s.needsFocus.has(r.id)) s.needsFocus.set(r.id, cx.focus_handle());
      for (const id of s.needsFocus.keys()) if (!needsRows.some(r => r.id === id)) s.needsFocus.delete(id);
      for (const key of s.openTiles) if (key.startsWith("needs:") && key !== "needs:more" && !needsKeys.has(key)) s.openTiles.delete(key);
      s.error = "";
      s.failed = false;
      s.hostAgeNotified = liveHostAge(v).text;
      if (s.autoLand && s.data) {
        s.autoLand = false;
        s.segment = landSystemSegment(v);
        if (v.role === "mission" && SYSTEM_SEGMENTS.includes(v.missionView)) v.missionView = s.segment;
      }
      const level = String(s.data?.level || "ok");
      v.sysLevel = level === "crit" || level === "warn" ? level : "ok";
      if (typeof v.updateBadge === "function") v.updateBadge();
      ok = true;
    } catch (err) {
      if (v.closed || seq !== s.seq) return;
      if (refresh && mSeq === s.manualRefreshSeq) s.manualRefreshState = "idle";
      s.error = err?.message || "System telemetry unavailable.";
      s.failed = true;
      s.hostAgeNotified = liveHostAge(v).text;
    } finally {
      if (!v.closed && seq === s.seq) {
        s.loading = false;
        if (refresh && mSeq === s.manualRefreshSeq) {
          if (ok) {
            const waitMs = Math.max(0, 350 - (Date.now() - startedMs));
            const showDone = (cx) => {
              if (v.closed || mSeq !== s.manualRefreshSeq) return;
              s.manualRefreshState = "done";
              cx.notify();
              if (typeof cx?.timer?.after === "function") {
                cx.timer.after(1200, (cx) => {
                  if (v.closed || mSeq !== s.manualRefreshSeq) return;
                  s.manualRefreshState = "idle";
                  cx.notify();
                });
              }
            };
            if (waitMs > 0 && typeof cx?.timer?.after === "function") {
              cx.timer.after(waitMs, showDone);
            } else {
              showDone(cx);
            }
          } else {
            s.manualRefreshState = "idle";
          }
        }
        cx.notify();
      }
    }
  });
  return true;
}

/** Desktop bonus: focus the live Herdr terminal of a team's agent (by its role name). */
export function focusFleetAgent(v, agent) {
  const target = findAgentTarget(
    { target_agent: String(agent?.name || ""), owner: String(agent?.owner || "") },
    liveAgentCandidates(),
    null,
    v.workspaces,
  );
  if (!target || target.kind !== "pane") return false;
  run("agent.focus", { terminal: target.terminal });
  return true;
}

/** Dither data ink: one violet for healthy data; red / amber only when a level is actually crit / warn. */
function levelColor(t, sc, level) {
  if (level === "crit") return sc.alertUrgent;
  if (level === "warn") return sc.alertWatch;
  if (level === "unknown") return t.dim || t.muted;
  return sc.rec;
}

/** AA text ink for a meter / vital level (the bar hue stays on marks only). */
function levelInk(t, sc, level) {
  if (level === "crit") return sc.urgentInk;
  if (level === "warn") return sc.watchInk;
  return t.muted;
}

/**
 * Dither meter (.tile-bar): a 6px square-cornered track (t.raised) whose filled run is a 12% tint
 * under ordered-Bayer cells that step sparse → dense toward the value. Violet unless the level is
 * actually warn / crit. `h < 6` (host vitals, 3px) draws the filled run solid. Pace = 2×10 ink tick.
 */
export function renderMeter(t, sc, id, pct, level, pacePct = null, segments = METER_SEGMENTS, { h = METER_H_PX } = {}) {
  const count = Math.max(4, Math.min(METER_SEGMENTS, Number(segments) || METER_SEGMENTS));
  const n = Math.max(0, Math.min(100, Number(pct) || 0));
  const filled = Math.round((n / 100) * count);
  const color = levelColor(t, sc, level);
  const hasPace = typeof pacePct === "number" && Number.isFinite(pacePct);
  const paceAt = hasPace ? Math.max(0, Math.min(count, Math.round((Math.max(0, Math.min(100, pacePct)) / 100) * count))) : -1;
  const dither = h >= METER_H_PX;
  const segs = [];
  for (let i = 0; i < count; i++) {
    if (hasPace && i === paceAt) {
      segs.push(div().w(2).h(10).bg(t.foreground).flex_none());
    }
    if (i >= filled) segs.push(div().flex_1().min_w(0).h(h).bg(t.raised));
    else if (dither) segs.push(ditherCell(color, ditherStep(i, filled), { h }));
    else segs.push(div().flex_1().min_w(0).h(h).bg(color));
  }
  if (hasPace && paceAt === count) {
    segs.push(div().w(2).h(10).bg(t.foreground).flex_none());
  }
  return h_flex().id(id).w_full().items_center().gap(0).children(segs);
}

/**
 * HS262: Segmented multi-tank capacity bar (one active cycle tank + up to 4 banked reserve tanks).
 * When expanded (`open`), shows each tank's label and expiry/usage sub-caption underneath.
 */
export function renderSegmentedMeter(t, sc, id, segments, level, open = false) {
  const list = Array.isArray(segments) ? segments : [];
  const bar = h_flex()
    .id(`${id}-seg-bar`)
    .w_full()
    .gap(4)
    .items_center()
    .children(
      list.map((seg, idx) => {
        if (seg && seg.kind === "active") {
          return div()
            .id(`${id}-seg-${idx}`)
            .flex_1()
            .min_w(0)
            .child(renderMeter(t, sc, `${id}-seg-meter-${idx}`, seg.pct, level === "ok" ? "" : level, seg.pace_pct, 8));
        }
        // Banked reset-credit reserve tank (calm square violet tint, no outline).
        return div()
          .id(`${id}-seg-${idx}`)
          .flex_1()
          .min_w(0)
          .h(METER_H_PX)
          .bg(tint(sc.rec, "40"));
      }),
    );
  if (!open) return bar;
  return v_flex()
    .id(`${id}-seg-wrap`)
    .w_full()
    .gap(4)
    .child(bar)
    .child(
      h_flex()
        .id(`${id}-seg-labels`)
        .w_full()
        .gap(4)
        .items_start()
        .children(
          list.map((seg, idx) =>
            v_flex()
              .id(`${id}-seg-lbl-${idx}`)
              .flex_1()
              .min_w(0)
              .gap(1)
              .child(div().text_size(typeScale().pill).font_semibold().text_color(t.foreground).truncate().child(String(seg?.label || "")))
              .when(Boolean(seg?.sub), (el) => el.child(div().text_size(typeScale().pill).text_color(t.muted).truncate().child(String(seg.sub)))),
          ),
        ),
    );
}

function card(t, id, title, right = "") {
  const ts = typeScale();
  return v_flex()
    .id(id)
    .w_full()
    .p(12)
    .gap(8)
    .rounded(10)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .justify_between()
        .items_center()
        .gap(8)
        .child(div().text_size(ts.cardTitle).font_semibold().text_color(t.foreground).child(title))
        .when(Boolean(right), (el) => el.child(div().text_size(ts.pill).text_color(t.muted).truncate().child(right))),
    );
}

function meterRow(t, sc, { id, label, sub, pct = null, level = "", icon = null }) {
  const ts = typeScale();
  const row = v_flex().id(id).w_full().gap(4).child(
    h_flex()
      .justify_between()
      .items_center()
      .gap(8)
      .child(
        h_flex()
          .gap(8)
          .items_center()
          .min_w(0)
          .when(Boolean(icon), (el) => el.child(iconEl(icon, 13, t.foreground)))
          .child(div().text_size(ts.sub).font_semibold().text_color(t.foreground).truncate().child(label)),
      )
      .child(div().text_size(ts.pill).text_color(levelInk(t, sc, level)).flex_none().child(sub)),
  );
  if (pct !== null) row.child(renderMeter(t, sc, `${id}-meter`, pct, level));
  return row;
}

/** Tap anything: open Quick Dump with this context when the view supports it (null-safe for tests). */
function openContext(v, ref, opts) {
  return typeof v?.openContextDump === "function" ? v.openContextDump(ref, opts) : false;
}

const DELIVERY_ROW_ID_RE = /^[1-9][0-9]{0,15}$/;

/** held_deliveries[] rows with a valid id (bounded by the server; no prompt text, subject preview only). */
export function stuckDeliveryRows(data) {
  const list = Array.isArray(data?.held_deliveries) ? data.held_deliveries : [];
  return list.filter((r) => r && DELIVERY_ROW_ID_RE.test(String(r.id)));
}

function stuckAge(sec) {
  const s = Math.max(0, Number(sec) || 0);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

/** A single list shared with the phone; the face only discloses explicit actions. */
export function toggleNeedsRow(v, id, cx) {
  const row = needsYouModel(v.system.data).rows.find(r => r.id === id);
  if (!row) return;
  const open = v.system.openTiles;
  const was = open.has(row.key);
  v.system.needsFocus.get(id)?.focus?.();
  for (const key of open) if (key.startsWith("needs:") && key !== "needs:more") open.delete(key);
  if (!was) open.add(row.key);
  cx?.notify?.();
}

export function renderNeedsYou(v, t, sc, data) {
  const model = needsYouModel(data);
  if (!model.count) return null;
  const ts = typeScale();
  const open = v.system.openTiles;
  const header = h_flex().id("sys-needs-h").w_full().items_center().justify_between().gap(8).px(12).min_h(48)
    .child(div().text_size(ts.pill).font_bold().text_color(t.muted).child(`NEEDS YOU · ${model.count}`));
  if (auditAllNeedsPrompt(model.allIds)) header.child(renderAuditButton(v, t, "needs", "all", "sys-needs", { label: `Audit all (${model.allIds.length})`, ids: model.allIds }));
  const el = v_flex().id("sys-needs").w_full().min_w(0).rounded(10).bg(t.background).border_1().border_color(t.border).child(header);
  const tags = { incident: "Sentry", agent: "Agents", delivery: "Deliveries", machine: "Machine", spend: "Spend" };
  for (const r of model.rows.slice(0, open.has("needs:more") ? undefined : 5)) {
    const expanded = open.has(r.key);
    const face = h_flex().id(`sys-needs-face-${r.id}`).w_full().min_h(52).px(12).gap(10).items_center().cursor_pointer()
      .hover(st => st.bg(t.hover || t.raised))
      .on_click((_e, cx) => toggleNeedsRow(v, r.id, cx))
      .on_key_down((e, cx) => {
        const key = e?.key ?? e?.keystroke?.key;
        if (["enter", "space", " "].includes(key) || (key === "escape" && expanded)) {
          cx?.stop_propagation?.(); toggleNeedsRow(v, r.id, cx);
        }
      })
      .child(div().size(8).rounded(999).flex_none().bg(r.level === "crit" ? sc.alertUrgent : sc.alertWatch))
      .child(v_flex().flex_1().min_w(0).gap(2)
        .child(div().text_size(ts.body).font_semibold().text_color(t.foreground).truncate().child(r.title))
        .child(div().text_size(ts.pill).text_color(t.muted).child([tags[r.kind], r.why].filter(Boolean).join(" · "))))
      .child(iconEl(expanded ? "chevron-down" : "chevron-right", 12, t.muted));
    if (v.system.needsFocus.has(r.id)) face.track_focus(v.system.needsFocus.get(r.id));
    const row = v_flex().id(`sys-needs-row-${r.id}`).w_full().border_t(1).border_color(t.border).child(face);
    if (expanded) {
      const body = v_flex().id(`sys-needs-body-${r.id}`).w_full().pl(30).pr(12).pb(12).gap(6);
      if (r.incident) {
        const a = r.incident;
        const code = storedCardCode(a.steer_card_code);
        const url = safeHttpUrl(a.permalink);
        body.child(div().text_size(ts.sub).text_color(t.muted).child([a.title, a.user_count ? `${a.user_count} users` : "", a.count ? `${a.count} events` : "", a.last_seen ? relativeTime(a.last_seen) : ""].filter(Boolean).join(" · ")));
        const acts = h_flex().gap(6).flex_wrap();
        const owner = alertWorkspace(a); // the card is this workspace's: no workspace, no card action
        if (code && owner) acts.child(actionButton(t, { id: `sys-alert-open-${model.rows.indexOf(r)}`, label: "Open card", onClick: (_e, cx) => v.openCardFromSystem(code, cx, owner) }));
        if (url) acts.child(actionButton(t, { id: `sys-alert-sentry-${model.rows.indexOf(r)}`, label: "Sentry ↗", variant: "subtle", onClick: () => openExternalUrl(url) }));
        if (code && owner) acts.child(actionButton(t, { id: `sys-alert-close-${model.rows.indexOf(r)}`, label: v.busyCode === code ? "Requesting…" : "Ask agent to close", disabled: v.busyCode === code, onClick: (_e, cx) => v.handleAlertCloseout({ code, owner }, cx) }));
        body.child(acts);
      } else if (r.kind === "delivery") {
        const list = renderStuckList(v, t, sc, data);
        if (list) body.child(list);
      } else {
        const target = v.promptTarget?.();
        body.child(h_flex().gap(8).flex_wrap()
          .child(actionButton(t, { id: `sys-needs-ask-${r.id}`, label: `Ask ${target?.label || "System"}…`, variant: "outlinePill", onClick: () => openContext(v, { kind: "needs", id: r.id }, { label: r.title, level: r.level }) })));
      }
      row.child(body);
    }
    el.child(row);
  }
  if (model.count > 5) el.child(actionButton(t, { id: "sys-needs-more", label: open.has("needs:more") ? "Show less" : `+${model.count - 5} more`, variant: "subtle", onClick: (_e, cx) => toggleTile(v, "needs:more", cx) }));
  return el;
}

/** Live › Needs you: the unfolded stuck-deliveries list (Retry · Dismiss · Ask System… + all). */
function renderStuckList(v, t, sc, data) {
  const rows = stuckDeliveryRows(data);
  if (!rows.length) return null;
  const ts = typeScale();
  const busy = v.system.deliveryBusy;
  const ws = v.workspaces || [];
  const ask = typeof v.promptTarget === "function" ? v.promptTarget() : null;
  const list = v_flex().id("sys-stuck").w_full();
  rows.forEach((r, idx) => {
    const id = String(r.id);
    const subj = String(r.subject_preview || "").trim() || (r.code ? `Card ${r.code}` : "A message");
    const acts = h_flex().gap(6).pt(4).items_center().flex_wrap()
      .child(actionButton(t, {
        id: `sys-stuck-${id}-retry`, label: busy.has(`retry:${id}`) ? "Retrying…" : "Retry", variant: "secondary",
        disabled: busy.has(`retry:${id}`), onClick: (_e, cx) => v.handleDeliveryAction("retry", id, cx),
      }))
      .child(actionButton(t, {
        id: `sys-stuck-${id}-dismiss`, label: "Dismiss", variant: "secondary",
        disabled: busy.has(`dismiss:${id}`), onClick: (_e, cx) => v.handleDeliveryAction("dismiss", id, cx),
      }));
    if (Number(r.attempts) >= 2 && ask) {
      acts.child(actionButton(t, {
        id: `sys-stuck-${id}-ask`, label: `Ask ${ask.label}…`, variant: "subtle",
        onClick: () => openContext(v, { kind: "outbox", id }, { owner: ask.owner, label: `${subj.slice(0, 40)} · keeps failing`, level: "warn" }),
      }));
    }
    list.child(
      v_flex()
        .id(`sys-stuck-${id}`)
        .w_full()
        .px(12)
        .py(10)
        .gap(2)
        .when(idx > 0, (el) => el.border_t(1).border_color(t.border))
        .child(h_flex().gap(8).items_center()
          .child(div().text_size(ts.pill).font_semibold().text_color(t.foreground).child(r.owner ? workspaceLabel(String(r.owner), ws) : "Unrouted"))
          .child(div().text_size(ts.pill).text_color(t.muted).child(stuckAge(r.age_s))))
        .child(div().text_size(ts.sub).font_semibold().text_color(t.foreground).child(subj))
        .child(div().text_size(ts.pill).text_color(t.muted).child(String(r.reason || "")))
        .child(acts),
    );
  });
  return list.child(
    h_flex()
      .id("sys-stuck-foot")
      .w_full()
      .px(12)
      .py(8)
      .gap(6)
      .justify_end()
      .border_t(1)
      .border_color(t.border)
      .child(actionButton(t, {
        id: "sys-stuck-retry-all", label: `Retry all (${rows.length})`, variant: "secondary",
        disabled: busy.has("retry-all"), onClick: (_e, cx) => v.handleDeliveryAction("retry-all", "", cx),
      }))
      .child(actionButton(t, {
        id: "sys-stuck-dismiss-all", label: `Dismiss all (${rows.length})`, variant: "secondary",
        disabled: busy.has("dismiss-all"), onClick: (_e, cx) => v.handleDeliveryAction("dismiss-all", "", cx),
      })),
  );
}

function catchupButton(v, t, owner, idPrefix) {
  const st = catchupButtonState(owner, v.catchupCooldowns);
  return actionButton(t, {
    id: `${idPrefix}-catchup-${owner}`,
    label: v.catchupBusy === owner ? "Requesting…" : st.label,
    icon: "refresh",
    variant: "outlinePill",
    compact: true,
    disabled: st.cooling || Boolean(v.catchupBusy),
    onClick: (_e, cx) => v.requestWorkspaceCatchup(owner, cx),
  });
}

function renderPools(v, t, sc, data) {
  const pools = Array.isArray(data?.pools) ? data.pools : [];
  const el = card(t, "sys-pools", "Subscription Pools", relativeTime(data?.collected_at));
  if (!pools.length) return el.child(div().text_size(typeScale().sub).text_color(t.muted).child("No pools reported."));
  el.children(
    pools.map((p, idx) => {
      const row = poolRow(p);
      const name = [row.brand.name, row.brand.tier].filter(Boolean).join(" · ");
      return meterRow(t, sc, {
        id: `sys-pool-${idx}`,
        label: name,
        sub: [row.pctLabel, row.sub].filter(Boolean).join(" · "),
        pct: row.hasPct ? row.pct : null,
        level: row.level,
        icon: row.brand.icon || null,
      });
    }),
  );
  return el;
}

function gb(x) {
  const n = Number(x);
  return Number.isFinite(n) ? n.toFixed(1) : "0.0";
}

function renderVitals(v, t, sc, data) {
  const m = data?.machine && typeof data.machine === "object" ? data.machine : {};
  const ram = m.ram || {};
  const swap = m.swap || {};
  const psi = m.psi || null;
  const load = Array.isArray(m.load) ? m.load.map((x) => Number(x) || 0).join(" · ") : "0 · 0 · 0";
  const el = card(t, "sys-vitals", String(m.host || "Host"), `load ${load} · up ${Number(m.uptime_days) || 0}d`);
  const lowRam = ram.avail_gb !== null && ram.avail_gb !== undefined && Number(ram.avail_gb) < 4;
  el.child(meterRow(t, sc, {
    id: "sys-memory",
    label: "Memory",
    sub: ram.avail_gb === null || ram.avail_gb === undefined ? "Unavailable" : `${gb(ram.used_gb)} / ${gb(ram.total_gb)} GB (${gb(ram.avail_gb)} GB free)`,
    pct: Number(ram.used_pct) || 0,
    level: lowRam || Number(ram.used_pct) >= 88 ? "warn" : "",
  }));
  const pLevel = psi?.level === "crit" ? "crit" : psi?.level === "warn" ? "warn" : "";
  el.child(meterRow(t, sc, {
    id: "sys-psi",
    label: "Memory pressure (PSI)",
    sub: psi ? `${(Number(psi.some_avg60) || 0).toFixed(1)}% · ${pLevel === "crit" ? "High" : pLevel === "warn" ? "Elevated" : "Healthy"}` : "Unavailable",
    pct: psi ? Number(psi.some_avg60) || 0 : 0,
    level: pLevel,
  }));
  el.child(meterRow(t, sc, {
    id: "sys-swap",
    label: swap.cold ? "Cold swap" : "Swap",
    sub: `${gb(swap.used_gb)} / ${gb(swap.total_gb)} GB (${swap.cold ? "no pressure" : `${Math.round(Number(swap.used_pct) || 0)}%`})`,
    pct: Number(swap.used_pct) || 0,
    level: swap.cold ? "" : (pLevel || lowRam ? meterLevel(swap.used_pct) : ""),
  }));
  (Array.isArray(m.disks) ? m.disks : []).forEach((dk, idx) => {
    const used = dk.used_gb !== undefined && dk.total_gb !== undefined ? `${dk.used_gb} / ${dk.total_gb} GB · ` : "";
    el.child(meterRow(t, sc, {
      id: `sys-disk-${idx}`,
      label: `Disk ${String(dk.mount || "")}`,
      sub: `${used}${dk.free_gb ?? "?"} GB free`,
      pct: Number(dk.used_pct) || 0,
      level: meterLevel(dk.used_pct),
    }));
  });
  const iw = incidentWatchLine(data?.incident_watch);
  el.child(meterRow(t, sc, { id: "sys-incident-watch", label: "Incident Watch", sub: iw.text, level: iw.level }));
  return el;
}

function fleetStateColor(t, sc, st) {
  if (st === "working") return sc.action;
  if (st === "blocked" || st === "error" || st === "shell") return sc.alertUrgent;
  if (st === "offline" || st === "unknown") return sc.alertWatch;
  return t.done || sc.alertResolved;
}

function fleetStateInk(t, sc, st) {
  if (st === "working") return sc.actionInk;
  if (st === "blocked" || st === "error" || st === "shell") return sc.urgentInk;
  if (st === "offline" || st === "unknown") return sc.watchInk;
  return sc.resolvedInk;
}

function renderFleetRow(v, t, sc, a, idPrefix) {
  const st = String(a.state || "unknown").toLowerCase();
  const color = fleetStateColor(t, sc, st);
  const tm = a.ticket_meta && a.ticket_meta.ticket ? a.ticket_meta : null;
  const chips = h_flex().gap(4).flex_wrap();
  if (tm) {
    const ticketUrl = safeHttpUrl(tm.ticket_url);
    if (ticketUrl) {
      chips.child(actionButton(t, { id: `${idPrefix}-ticket-${a.name}`, label: `${tm.ticket} ↗`, variant: "subtle", onClick: () => openExternalUrl(ticketUrl) }));
    } else {
      // No safe ticket URL: a static badge, never a button that opens nothing.
      chips.child(div().id(`${idPrefix}-ticket-${a.name}`).child(pill(t, String(tm.ticket), { fg: t.muted, bg: t.raised })));
    }
    const prUrl = safeHttpUrl(tm.pr_url);
    if (tm.pr && prUrl) chips.child(actionButton(t, { id: `${idPrefix}-pr-${a.name}`, label: `${tm.pr} ↗`, variant: "subtle", onClick: () => openExternalUrl(prUrl) }));
    if (tm.status) chips.child(div().text_size(typeScale().pill).text_color(t.muted).child(String(tm.status)));
  }
  const ts = typeScale();
  const modelMark = providerMarkEl(providerMark(a, { live: true }), t.muted, 15);
  return h_flex()
    .id(`${idPrefix}-agent-${a.name}`)
    .w_full()
    .px(8)
    .py(8)
    .gap(8)
    .items_center()
    .rounded(6)
    .bg(t.surface)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover || t.raised))
    .on_click(() => focusFleetAgent(v, a))
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .gap(4)
        .child(
          h_flex()
            .gap(8)
            .items_center()
            .child(div().text_size(ts.cardTitle).font_semibold().text_color(t.foreground).truncate().child(String(a.display_label || a.name || "")))
            .when(a.state === "shell", (el) => el.child(div().text_size(ts.pill).text_color(t.muted).child("Bare shell"))),
        )
        .when(Boolean(tm), (el) => el.child(chips)),
    )
    .when(Boolean(modelMark), (el) => el.child(modelMark))
    .child(
      h_flex()
        .px(8)
        .py(2)
        .rounded(6)
        .bg(sc.badgeBg(color))
        .flex_none()
        .child(div().text_size(ts.pill).font_semibold().text_color(fleetStateInk(t, sc, st)).child(st)),
    );
}

// HS202 (D184) Option C: a quiet 7px recency dot + short tabular age stand in for the DONE pill inside
// the idle / ready drawer. fresh = solid accent, today = solid muted, cold / unknown = hollow muted ring.
function idleRecencyMark(t, sc, row) {
  const dot = div().w(6).h(6).flex_none();
  const accent = sc.action || t.accent;
  const styled = row.tier === "fresh" ? dot.bg(accent)
    : row.tier === "today" ? dot.bg(t.muted)
    : dot.border_1().border_color(row.tier === "unknown" ? (t.dim || t.muted) : t.muted);
  const bright = row.tier === "fresh" || row.tier === "today";
  return h_flex()
    .gap(8)
    .items_center()
    .flex_none()
    .child(styled)
    .child(h_flex().w(26).justify_end().child(
      div().text_size(typeScale().pill).font_semibold().text_color(bright ? t.foreground : t.muted).child(row.label),
    ));
}

function renderIdleRow(v, t, sc, row, idPrefix) {
  const ts = typeScale();
  const a = row.agent;
  const modelMark = providerMarkEl(providerMark(a, { live: true }), t.muted, 15);
  const cold = row.tier === "cold";
  return h_flex()
    .id(`${idPrefix}-agent-${a.name}`)
    .w_full()
    .px(8)
    .py(8)
    .gap(8)
    .items_center()
    .rounded(6)
    .bg(t.surface)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover || t.raised))
    .on_click(() => focusFleetAgent(v, a))
    .child(
      h_flex()
        .flex_1()
        .min_w(0)
        .gap(8)
        .items_center()
        .child(div().text_size(ts.cardTitle).font_semibold().text_color(cold ? t.muted : t.foreground).truncate().child(String(a.display_label || a.name || "")))
        .when(Boolean(a.app) && !modelMark, (el) => el.child(div().text_size(ts.pill).text_color(t.muted).child(String(a.app)))),
    )
    .when(Boolean(modelMark), (el) => el.child(modelMark))
    .child(idleRecencyMark(t, sc, row));
}

// ---- Live: one Teams hairline list -------------------------------------------------------------

/** Small-caps section head in one run: `TEAMS · 2 ACTIVE` (bold muted, uppercase). */
function sectionLabel(t, id, label, right = "") {
  const ts = typeScale();
  const text = right ? `${label} · ${right}` : label;
  return h_flex()
    .id(id)
    .gap(8)
    .items_center()
    .min_w(0)
    .child(div().min_w(0).text_size(ts.pill).font_bold().text_color(t.muted).truncate().child(text.toUpperCase()));
}

function teamToneColor(t, sc, tone) {
  if (tone === "crit") return sc.alertUrgent;
  if (tone === "warn") return sc.alertWatch;
  if (tone === "ok") return sc.rec;
  return t.dim || t.muted;
}

/** Expanded team: down notes or the Pulse line, live roles, then the idle / ready drawer. */
function renderTeamBody(v, t, sc, team, nowSec) {
  const ts = typeScale();
  const body = v_flex().id(`sys-team-body-${team.owner}`).w_full().gap(4).pt(4);
  if (team.focus) {
    const f = team.focus;
    const cap = f.jobs_cap === null ? "" : ` (cap ${f.jobs_cap})`;
    const section = (label, rows) => v_flex().gap(3)
      .child(div().text_size(ts.sub).font_semibold().text_color(t.foreground).child(label))
      .children(rows.map((row) => div().text_size(ts.sub).text_color(t.muted).child(row)));
    body.child(v_flex().gap(3)
      .child(div().text_size(ts.sub).font_semibold().text_color(t.foreground).child(`Running Now (${f.running.length})${cap}`))
      .children(f.running.map((r) => {
        const mark = r.app ? providerMarkEl(providerMark(r, { live: true }), t.muted, 15) : null;
        return h_flex().gap(6).items_center()
          .child(div().min_w(0).text_size(ts.sub).text_color(t.muted).truncate()
            .child([r.title, r.elapsed, r.app ? "" : r.model].filter(Boolean).join(" · ")))
          .when(Boolean(mark), (el) => el.child(mark));
      })));
    if (f.queued.length) body.child(section(`Queued Next (${f.queued.length})`,
      f.queued.map((q) => [q.title, q.age].filter(Boolean).join(" · "))));
    if (f.shipped.length) body.child(section(`Shipped Today (${f.shipped.length})`,
      f.shipped.map((s) => [s.title, s.age].filter(Boolean).join(" · "))));
  }
  if (team.downNotes.length) {
    body.child(div().text_size(ts.sub).font_semibold().text_color(sc.watchInk).child(team.downNotes.join(" · ")));
  } else if (team.pulse) {
    const line = pulseSummaryLine(team.pulse);
    if (line) body.child(div().text_size(ts.sub).text_color(t.muted).child(line));
  }
  if (team.live.length) {
    body.children(team.live.map((a) => renderFleetRow(v, t, sc, a, `sys-${team.owner}`)));
  } else {
    body.child(div().text_size(ts.sub).text_color(t.muted).child(team.size && team.quiet.length === team.size ? `All ${team.size} roles ready.` : "No roles active."));
  }
  if (team.quiet.length) {
    const open = v.system.openIdle.has(team.owner);
    const idle = prepareIdleAgents(team.quiet, nowSec);
    const accent = sc.action || t.accent;
    body.child(
      h_flex()
        .id(`sys-idle-toggle-${team.owner}`)
        .justify_between()
        .items_center()
        .py(4)
        .cursor_pointer()
        .on_click((_e, cx) => {
          if (open) v.system.openIdle.delete(team.owner);
          else v.system.openIdle.add(team.owner);
          cx.notify();
        })
        .child(div().text_size(ts.sub).font_semibold().text_color(t.muted).child(`${open ? "▾" : "▸"} ${team.quiet.length} idle / ready`))
        .child(idle.hasRecencyData
          ? div().text_size(ts.pill).font_semibold().text_color(idle.activeTodayCount > 0 ? accent : (t.dim || t.muted)).child(`${idle.activeTodayCount} active today`)
          : div().text_size(ts.pill).text_color(t.dim || t.muted).child(open ? "hide" : "show")),
    );
    if (open) body.children(idle.rows.map((row) => renderIdleRow(v, t, sc, row, `sys-${team.owner}-idle`)));
  }
  return body;
}

function renderFocusRail(t, sc, focus, owner) {
  const ts = typeScale();
  const mode = focusPipelineState(focus);
  const done = focus.shipped.length;
  const now = focus.running.length;
  const next = focus.queued.length;
  const segments = now
    ? [[done, t.muted], [now, sc.rec], [next, t.border]]
    : [[1, t.border], [next, sc.watchInk]];
  const counts = now ? `${done} DONE · ${now} NOW · ${next} NEXT`
    : mode === "stalled" ? `0 NOW · ${next} WAITING` : "ALL CLEAR · 0 now · 0 next";
  // Hand-set text carries its age and dims once stale; the server already dropped an expired stall line.
  const label = [counts, focusSetAgeText(focus)].filter(Boolean).join(" · ");
  return v_flex().id(`sys-focus-rail-${owner}`).gap(3)
    .child(div().text_size(ts.body).font_semibold().text_color(focus.stale ? t.muted : t.foreground).child(focus.headline))
    .child(h_flex().w_full().children(segments.flatMap(([count, color]) =>
      Array.from({ length: count }, () => div().flex_1().h(mode === "clear" ? 1 : 3).bg(color)))))
    .child(div().text_size(ts.sub).text_color(t.muted).child(label))
    .when(mode === "stalled", (el) => el.child(div().text_size(ts.sub).text_color(sc.watchInk)
      .child(`STALLED · ${focus.stall_reason || DEFAULT_STALL_REASON}`)));
}

/**
 * One team row: dot · name over "N agents" (teamTileModel) · Catch me up (active) or a muted
 * "standby". A click on the row expands its roles; the button stops propagation.
 */
function renderTeamRow(v, t, sc, team, idx, nowSec) {
  const ts = typeScale();
  const key = `team:${team.owner}`;
  const open = v.system.openTiles.has(key);
  const tile = team.tile || { tone: "unknown", value: "", subvalue: "" };
  const standby = !team.active;
  const color = teamToneColor(t, sc, tile.tone);
  // Dither square marks: solid while active, a hollow square for standby.
  const dot = squareDot(color, { hollow: standby, id: `sys-team-dot-${team.owner}` });
  const sub = [tile.value, tile.subvalue].filter(Boolean).join(" · ");
  const waiting = waitingPill(team.pulse);
  const head = h_flex()
    .id(`sys-team-head-${team.owner}`)
    .w_full()
    .gap(12)
    .items_center()
    .cursor_pointer()
    .on_click((_e, cx) => toggleTile(v, key, cx))
    .child(dot)
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .gap(2)
        .child(team.isSystem
          ? h_flex().child(ownerBadge(t, team.owner, v.workspaces || [], { size: ts.body, id: `sys-team-mark-${team.owner}` }))
          : div().text_size(ts.body).font_semibold().text_color(standby ? t.muted : t.foreground).truncate().child(team.teamName))
        .when(Boolean(sub), (el) => el.child(div().text_size(ts.sub).text_color(t.muted).truncate().child(sub))),
    )
    .child(standby
      ? div().flex_none().text_size(ts.pill).text_color(t.dim || t.muted).child("standby")
      : catchupButton(v, t, team.owner, "sys-team"));
  return v_flex()
    .id(`sys-team-${team.owner}`)
    .w_full()
    .min_h(58)
    .px(14)
    .py(10)
    .gap(4)
    .justify_center()
    .hover((st) => st.bg(t.hover || t.raised))
    .when(idx > 0, (el) => el.border_t(1).border_color(t.border))
    .child(head)
    // Waiting on you, said as the blocking card's subject; a click opens that card's Detail.
    .when(Boolean(waiting), (el) => el.child(
      h_flex()
        .id(`sys-team-waiting-${team.owner}`)
        .w_full()
        .gap(8)
        .py(4)
        .items_center()
        .rounded(6)
        .cursor_pointer()
        .hover((st) => st.bg(t.raised))
        .on_click((_e, cx) => v.openCardFromSystem(waiting.code, cx, waiting.owner))
        .child(div().flex_1().min_w(0).text_size(ts.sub).font_semibold().text_color(color).truncate().child(waiting.text))
        .child(div().flex_none().text_size(ts.pill).text_color(t.muted).child(waiting.meta)),
    ))
    .when(Boolean(team.focus), (el) => el.child(renderFocusRail(t, sc, team.focus, team.owner)))
    .when(open, (el) => el.child(renderTeamBody(v, t, sc, team, nowSec)));
}

/** ONE Teams list: the System row pinned (any state), then active (crit → warn → ok), standby beneath. */
function renderTeamsList(v, t, sc, teams, nowSec) {
  const all = teams.teams || [...teams.active, ...teams.inactive];
  // A pinned System row alone (no roles or Pulse yet) is still "no teams reported": the empty state.
  if (!all.some((team) => team.size || team.pulse || team.focus)) return null;
  const card = v_flex()
    .id("sys-teams")
    .w_full()
    .rounded(10)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .children(all.map((team, idx) => renderTeamRow(v, t, sc, team, idx, nowSec)));
  return v_flex()
    .id("sys-teams-sec")
    .w_full()
    .gap(8)
    .child(sectionLabel(t, "sys-teams-h", "Teams", `${typeof teams.activeCount === "number" ? teams.activeCount : teams.active.length} active`))
    .child(card);
}

function systemHeader(v, t, title, strip, hostParts = null) {
  const ts = typeScale();
  const s = v.system;
  const data = s.data;
  const stripEl = hostParts && hostParts.host
    ? h_flex()
      .id("sys-strip")
      .gap(8)
      .items_center()
      // A machine place: the host name only (the `>_` mark belongs to the System team).
      .child(pill(t, hostParts.host, { fg: t.foreground, bg: t.raised, size: ts.pill }))
      .when(Boolean(hostParts.uptime), (row) => row.child(div().text_size(ts.pill).text_color(t.muted).truncate().child(`· ${hostParts.uptime}`)))
    : (strip ? div().id("sys-strip").text_size(ts.sub).text_color(t.muted).truncate().child(strip) : null);
  return h_flex()
    .w_full()
    .justify_between()
    .items_center()
    .gap(8)
    .child(
      v_flex()
        .min_w(0)
        .gap(4)
        .child(
          h_flex()
            .gap(8)
            .items_center()
            .child(div().text_size(ts.heading).font_bold().text_color(t.foreground).child(title))
            .child(div().text_size(ts.pill).text_color(t.muted).child(data?.collected_at ? `Updated ${relativeTime(data.collected_at)}` : "")),
        )
        .when(Boolean(stripEl), (el) => el.child(stripEl)),
    )
    .child(actionButton(t, {
      id: "sys-refresh",
      label: (s.loading || s.manualRefreshState === "loading")
        ? "Refreshing…"
        : (s.manualRefreshState === "done" ? "Updated" : "Refresh"),
      icon: (!s.loading && s.manualRefreshState === "done") ? "check" : "refresh",
      variant: (!s.loading && s.manualRefreshState === "done") ? "quiet" : "secondary",
      compact: true,
      activeColor: (!s.loading && s.manualRefreshState === "done") ? (t.done || t.foreground) : null,
      disabled: s.loading || s.manualRefreshState === "loading",
      onClick: (_e, cx) => loadSystem(v, cx, { refresh: true }),
    }));
}

function systemShell(v, t, sc, title, strip, hostParts = null) {
  const ts = typeScale();
  const s = v.system;
  const root = v_flex().id("sys-root").w_full().gap(12).child(systemHeader(v, t, title, strip, hostParts));
  if (s.error) root.child(div().text_size(ts.sub).text_color(sc.urgentInk).child(s.error));
  if (!s.data) root.child(div().text_size(ts.body).text_color(t.muted).child(s.loading ? "Loading live telemetry…" : "No telemetry yet."));
  return root;
}

/** Live columns: the drawer is 1; Mission Control is 1 below 520px, then 2 (vitals | teams). */
export function liveColumns(surface, widthPx = 0) {
  if (surface !== "mission") return 1;
  const w = Number(widthPx);
  if (!Number.isFinite(w) || w <= 0) return 2;
  return w < 520 ? 1 : 2;
}

const BAND_CAPACITY = "band:capacity";
const BAND_HOST = "band:host";
const BAND_INFRA = "band:infra";
const BAND_INFRA_HIDE = "band:infra-hide";

function vitalInk(t, sc, level) {
  if (level === "crit") return sc.urgentInk;
  if (level === "warn") return sc.watchInk;
  if (level === "unknown") return t.muted;
  return t.foreground;
}

/**
 * The 2-column vitals band: combined Fleet Quota rollup across fresh Capacity pools (or the single
 * pool directly when only one exists) beside Mem / Disk / Swap / Load slim meters. One hairline
 * card; a click on a column expands the full individual Capacity or Host tiles below it.
 */
function renderVitalsBand(v, t, sc, vit, hostName = "", hostAge = "") {
  const ts = typeScale();
  const q = vit.quota;
  const capOpen = v.system.openTiles.has(BAND_CAPACITY);
  const hostOpen = v.system.openTiles.has(BAND_HOST);
  const head = (label, open, age = "") => h_flex()
    .gap(8)
    .items_center()
    .child(div().flex_1().min_w(0).text_size(ts.pill).font_semibold().text_color(t.muted).truncate().child(label))
    .when(Boolean(age), (el) => el.child(div().id("sys-band-host-age").flex_none().text_size(ts.pill).font_semibold().text_color(sc.watchInk).child(age)))
    .child(div().flex_none().text_size(ts.pill).text_color(t.dim || t.muted).child(open ? "▾" : "▸"));
  const quota = v_flex()
    .id("sys-band-quota")
    .flex_1()
    .min_w(0)
    .p(12)
    .gap(4)
    .cursor_pointer()
    .hover((st) => st.bg(t.hover || t.raised))
    .on_click((_e, cx) => toggleTile(v, BAND_CAPACITY, cx))
    .child(head("QUOTA", capOpen));
  if (q) {
    quota.child(div().id("sys-band-quota-value").text_size(ts.title).font_bold().text_color(vitalInk(t, sc, q.level)).truncate().child(q.value));
    if (q.segments) quota.child(renderSegmentedMeter(t, sc, "sys-band-quota-meter", q.segments, q.level, false));
    else if (q.pct !== null) quota.child(renderMeter(t, sc, "sys-band-quota-meter", q.pct, q.level === "ok" ? "" : q.level, q.pace_pct));
    if (q.sub) quota.child(div().text_size(ts.sub).text_color(t.muted).truncate().child(q.sub));
  } else {
    quota.child(div().text_size(ts.sub).text_color(t.muted).child("No pools reported"));
  }
  const host = v_flex()
    .id("sys-band-host")
    .flex_1()
    .min_w(0)
    .p(12)
    .gap(8)
    .cursor_pointer()
    .hover((st) => st.bg(t.hover || t.raised))
    .on_click((_e, cx) => toggleTile(v, BAND_HOST, cx))
    .child(head(hostName ? hostName.toUpperCase() : "HOST", hostOpen, hostAge));
  if (vit.host.length) {
    host.children(vit.host.map((hv) => {
      const ref = cleanContextRef({ kind: "tile", id: String(hv.id || "") });
      const row = h_flex()
        .id(`sys-band-${hv.id}`)
        .w_full()
        .gap(8)
        .items_center();
      // Tap anything: a vitals row opens Quick Dump about that tile; the column head still expands.
      if (ref) {
        row.cursor_pointer().on_click((_e, cx) => {
          if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
          openContext(v, ref, { label: `${hv.label} ${hv.value}${hostName ? ` · ${hostName}` : ""}`, level: hv.level });
        });
      }
      return row
        .child(div().w(36).flex_none().text_size(ts.sub).text_color(t.muted).child(hv.label))
        .child(hv.pct !== null
          ? div().flex_1().min_w(0).child(renderMeter(t, sc, `sys-band-${hv.id}-meter`, hv.pct, hv.level === "ok" ? "" : hv.level, null, 10, { h: 3 }))
          : div().flex_1().min_w(0))
        .child(h_flex().w(40).flex_none().justify_end().child(div().text_size(ts.sub).font_semibold().text_color(vitalInk(t, sc, hv.level)).child(hv.value)));
    }));
  } else {
    host.child(div().text_size(ts.sub).text_color(t.muted).child("No host vitals"));
  }
  return h_flex()
    .id("sys-vitals-band")
    .w_full()
    .items_stretch()
    .rounded(10)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(quota)
    .child(div().w(1).flex_none().bg(t.border))
    .child(host);
}

/** One expanded tile group (Capacity, Host, Watchers, …) with its legacy sys-* id. */
function renderTileGroup(v, t, sc, g, columns, ids) {
  const id = Object.prototype.hasOwnProperty.call(LEGACY_GROUP_IDS, g.id) ? LEGACY_GROUP_IDS[g.id] : `sys-tiles-${g.id}`;
  const el = v_flex()
    .id(id)
    .w_full()
    .gap(8)
    .child(sectionLabel(t, `${id}-h`, g.label.toUpperCase(), g.tiles.length ? String(g.tiles.length) : ""));
  if (g.tiles.length) return el.child(renderTileGrid(v, t, sc, g.tiles, columns, ids, g.id));
  const own = (o, k) => (Object.prototype.hasOwnProperty.call(o, k) ? o[k] : "");
  const setup = renderSetupRow(v, t, own(GROUP_SETUP_SLUGS, g.id), `sys-tiles-${g.id}-empty`);
  return el.child(
    v_flex()
      .id(`sys-tiles-${g.id}-empty`)
      .w_full()
      .p(12)
      .gap(8)
      .items_center()
      .rounded(8)
      .border_1()
      .border_color(t.border)
      .child(div().text_size(typeScale().sub).text_color(t.muted).child(own(GROUP_EMPTY_TEXT, g.id) || "Nothing reporting yet."))
      .when(Boolean(setup), (box) => box.child(setup)),
  );
}

/** Quiet 1-line infra footer; opens on its own while any watcher / service tile warns. */
function renderInfraFooter(v, t, sc, groups, columns, ids) {
  const ts = typeScale();
  const sum = liveInfraSummary(groups);
  const loud = sum.level !== "ok";
  const open = loud ? !v.system.openTiles.has(BAND_INFRA_HIDE) : v.system.openTiles.has(BAND_INFRA);
  const color = sum.level === "crit" ? sc.alertUrgent : (loud ? sc.alertWatch : sc.rec);
  const row = h_flex()
    .id("sys-infra")
    .w_full()
    .px(12)
    .py(8)
    .gap(8)
    .items_center()
    .rounded(8)
    .bg(loud ? tint(color, "14") : t.background)
    .cursor_pointer()
    .hover((st) => st.bg(t.hover || t.raised))
    .on_click((_e, cx) => toggleTile(v, loud ? BAND_INFRA_HIDE : BAND_INFRA, cx))
    .child(squareDot(color))
    .child(div().flex_1().min_w(0).text_size(ts.sub).font_semibold().text_color(sum.level === "crit" ? sc.urgentInk : loud ? sc.watchInk : t.muted).truncate().child(sum.text))
    .child(div().flex_none().text_size(ts.pill).text_color(t.dim || t.muted).child(open ? "▾" : "▸"));
  const el = v_flex().id("sys-infra-sec").w_full().gap(12).child(row);
  if (open) {
    el.children(sum.groups.map((g) => renderTileGroup(v, t, sc, g, columns, ids)));
    // No watcher has ever reported: the unfolded footer offers the 1-click watchers setup.
    if (!sum.groups.some((g) => g.id === "watchers")) el.child(renderTileGroup(v, t, sc, { id: "watchers", label: "Watchers", tiles: [] }, columns, ids));
  }
  return el;
}

/** No teams reported: the quiet line plus a 1-click setup row. */
function renderTeamsEmpty(v, t) {
  const row = renderSetupRow(v, t, "teams", "sys-teams-empty");
  return v_flex()
    .id("sys-teams-empty")
    .w_full()
    .gap(8)
    .child(div().text_size(typeScale().body).text_color(t.muted).child("No agents reported yet."))
    .when(Boolean(row), (el) => el.child(row));
}

/** Live: "is everything ok right now?" — vitals band, Needs you (only while alerting), Teams, infra. */
export function renderLiveView(v, t, { columns = 1, tileColumns = 2, nowSec = Date.now() / 1000 } = {}) {
  const sc = semanticColors(t);
  const data = v.system.data;
  const strip = data ? [Array.isArray(data.tiles) ? machineStripSummary(data) : "", fleetStripSummary(data)].filter(Boolean).join(" · ") : "";
  const root = systemShell(v, t, sc, "Live", strip);
  if (!data) return root;
  const scopes = scopeAlerts(data);
  const teams = fleetByTeam(data.fleet, data.pulse, {
    teamOrder: (v.workspaces || []).map((w) => w?.id), workspaces: v.workspaces || [], focus: data.focus,
  });
  const colA = [];
  let infra = null;
  if (Array.isArray(data.tiles)) {
    const groups = machineTileGroups(data, [mediaCacheTile(v)]);
    const ids = tileElementIds(groups);
    // The host column is headed by the machine's own name (a machine place, never a team).
    // HS622: a host reading past 120s (or a failed load) blanks the host rows and names its age.
    const age = liveHostAge(v, nowSec * 1000);
    colA.push(renderVitalsBand(v, t, sc, liveVitals(groups, { hostStale: age.stale }), machineStripParts(data).host, age.text));
    for (const [key, gid] of [[BAND_CAPACITY, "capacity"], [BAND_HOST, "host"]]) {
      const g = groups.find((x) => x.id === gid);
      if (g && v.system.openTiles.has(key)) colA.push(renderTileGroup(v, t, sc, gid === "host" && age.stale ? blankHostGroup(g) : g, tileColumns, ids));
    }
    infra = renderInfraFooter(v, t, sc, groups, tileColumns, ids);
  } else {
    // Older server (no tiles[]): the pre-tile Pools + Host Vitals cards stand in for the band.
    colA.push(renderPools(v, t, sc, data), renderVitals(v, t, sc, data));
  }
  const needs = renderNeedsYou(v, t, sc, data);
  if (needs) colA.push(needs);
  const teamsEl = renderTeamsList(v, t, sc, teams, nowSec) || renderTeamsEmpty(v, t);
  const tail = infra ? [infra] : [];
  if (columns >= 2) {
    return root.child(
      h_flex()
        .id("sys-grid")
        .w_full()
        .gap(12)
        .items_start()
        .child(v_flex().id("sys-col-a").flex_1().min_w(0).gap(12).children([...colA, ...tail]))
        .child(v_flex().id("sys-col-b").flex_1().min_w(0).gap(12).child(teamsEl)),
    );
  }
  return root.children(colA).child(teamsEl).children(tail);
}

// ---- Machine tile grid --------------------------------------------------------------------------

/** Herdr's own Steer-service tile: the desktop media cache (the PWA shows its offline cache here). */
export function mediaCacheTile(v) {
  const entries = v?.media?.entries;
  let ready = 0;
  if (entries && typeof entries === "object") {
    for (const k of Object.keys(entries)) if (entries[k] && entries[k].state === "ready") ready += 1;
  }
  return {
    id: "media-cache",
    group: "service",
    source: "herdr",
    label: "Media cache",
    value: ready ? `${ready} cached` : "Empty",
    level: "ok",
    detail: "Attachments on this desktop",
    more: ["Cleared on Sign out, a 401 or a server change"],
  };
}

const LEGACY_TILE_IDS = Object.freeze({ memory: "sys-memory", pressure: "sys-psi", swap: "sys-swap", "incident-watch": "sys-incident-watch" });
const LEGACY_GROUP_IDS = Object.freeze({ capacity: "sys-pools", host: "sys-vitals" });

/** Element ids per tile: the pre-#4 sys-* ids for local tiles (sys-pool-N, sys-disk-N, sys-memory …). */
export function tileElementIds(groups) {
  const ids = Object.create(null);
  let pool = 0;
  let disk = 0;
  for (const g of groups) {
    for (const tile of g.tiles) {
      const key = `${tile.source}:${tile.id}`;
      let id = "";
      if (tile.source === "local") {
        if (g.id === "capacity") id = `sys-pool-${pool++}`;
        else if (tile.id.startsWith("disk-")) id = `sys-disk-${disk++}`;
        else if (Object.prototype.hasOwnProperty.call(LEGACY_TILE_IDS, tile.id)) id = LEGACY_TILE_IDS[tile.id];
      }
      ids[key] = id || `sys-tile-${tile.source}-${tile.id}`;
    }
  }
  return ids;
}

function toggleTile(v, key, cx) {
  const open = v.system.openTiles;
  if (open.has(key)) open.delete(key);
  else open.add(key);
  cx.notify();
}

export function renderTile(v, t, sc, tile, elId) {
  const ts = typeScale();
  const key = `${tile.source}:${tile.id}`;
  const open = v.system.openTiles.has(key);
  const tone = levelColor(t, sc, tile.level === "ok" ? "" : tile.level);
  const loud = tile.level === "warn" || tile.level === "crit";
  const dot = squareDot(tone, { hollow: tile.level === "unknown" });
  const el = v_flex()
    .id(elId)
    .flex_1()
    .min_w(0)
    .p(8)
    .gap(4)
    .rounded(8)
    .bg(t.background)
    .border_1()
    .border_color(loud ? tint(tone, "88") : t.border)
    .cursor_pointer()
    .hover((st) => st.bg(t.hover || t.raised))
    .on_click((_e, cx) => toggleTile(v, key, cx))
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .child(dot)
        .child(div().flex_1().min_w(0).text_size(ts.pill).font_semibold().text_color(t.muted).truncate().child(tile.label.toUpperCase()))
        .when(Boolean(tile.icon), (row) => row.child(iconEl(tile.icon, 12, t.foreground))),
    )
    .child(
      tile.subvalue
        ? h_flex()
          .gap(8)
          .items_center()
          .child(
            div()
              .text_size(ts.heading)
              .font_semibold()
              .text_color(tile.level === "unknown" ? t.muted : t.foreground)
              .truncate()
              .child(tile.unit ? `${tile.value} ${tile.unit}` : tile.value),
          )
          .child(pill(t, tile.subvalue, { fg: sc.actionInk, bg: tint(sc.action, "1c"), size: ts.pill }))
        : div()
          .text_size(ts.heading)
          .font_semibold()
          .text_color(tile.level === "unknown" ? t.muted : t.foreground)
          .truncate()
          .child(tile.unit ? `${tile.value} ${tile.unit}` : tile.value),
    );
  const segs = Array.isArray(tile.segments) && tile.segments.length > 1 ? tile.segments : null;
  if (segs) el.child(renderSegmentedMeter(t, sc, `${elId}-meter`, segs, tile.level, open));
  else if (tile.pct !== null) el.child(renderMeter(t, sc, `${elId}-meter`, tile.pct, tile.level === "ok" ? "" : tile.level, tile.pace_pct));
  if (tile.detail) el.child(div().text_size(ts.pill).text_color(t.muted).truncate().child(tile.detail));
  if (open && tile.more.length) {
    el.child(
      v_flex()
        .id(`${elId}-more`)
        .pt(4)
        .gap(2)
        .border_t(1)
        .border_color(t.border)
        .children(tile.more.map((line) => div().text_size(ts.pill).text_color(t.muted).child(line))),
    );
  }
  // A warn / crit tile carries one calm fix button (its id is slug-validated before anything is sent).
  if (loud && tile.group !== "routines" && !tile.id.startsWith("box-")) {
    const audit = renderAuditButton(v, t, "tile", tile.id, elId);
    if (audit) el.child(audit);
  }
  // HS231: an expanded routine tile offers one read-only nudge: Quick Dump pre-filled for its
  // workspace. actionButton stops propagation, so the tap never toggles the tile.
  const act = tile.action && tile.action.kind === "steer" ? tile.action : null;
  if (open && act) {
    el.child(
      h_flex()
        .id(`${elId}-act`)
        .pt(4)
        .child(actionButton(t, {
          id: `${elId}-steer`,
          label: act.label || "Steer routine",
          icon: "dump-plus",
          variant: "secondary",
          onClick: () => steerFromTile(v, act),
        })),
    );
  }
  return el;
}

/** Open Quick Dump with the routine's workspace selected and its prefill merged into the draft. */
export function steerFromTile(v, action) {
  const act = normalizeTileAction(action);
  if (!act || typeof v?.openDumpDialog !== "function") return false;
  v.openDumpDialog({ owner: act.owner, prefill: act.prefill });
  return true;
}

function renderTileGrid(v, t, sc, tiles, columns, ids, gid) {
  const rows = [];
  for (let i = 0; i < tiles.length; i += columns) {
    const slice = tiles.slice(i, i + columns);
    const row = h_flex().id(`sys-tiles-${gid}-row-${i / columns}`).w_full().gap(8).items_stretch();
    for (const tile of slice) row.child(renderTile(v, t, sc, tile, ids[`${tile.source}:${tile.id}`]));
    for (let k = slice.length; k < columns; k++) row.child(div().flex_1().min_w(0));
    rows.push(row);
  }
  return v_flex().w_full().gap(8).children(rows);
}

const PLAYBOOK_FILTERS = Object.freeze([
  Object.freeze({ id: "scheduled", key: "scheduled", label: "Scheduled" }),
  Object.freeze({ id: "on-demand", key: "onDemand", label: "On demand" }),
]);

/** Filter toggle (handler only): none pressed = everything; both pressed reads the same. */
export function togglePlaybookFilter(v, key, cx) {
  const f = v.system.playbookFilter || { scheduled: false, onDemand: false };
  if (key !== "scheduled" && key !== "onDemand") return false;
  v.system.playbookFilter = { ...f, [key]: f[key] !== true };
  cx.notify();
  return true;
}

function renderPlaybookFilters(v, t) {
  const f = v.system.playbookFilter || {};
  return h_flex()
    .id("sys-pb-filters")
    .gap(6)
    .flex_wrap()
    .children(PLAYBOOK_FILTERS.map((it) => chip(t, {
      id: `sys-pb-filter-${it.id}`,
      label: it.label,
      active: f[it.key] === true,
      onClick: (_e, cx) => togglePlaybookFilter(v, it.key, cx),
    })));
}

/** No playbooks at all: the quiet line plus a 1-click setup row. */
function renderPlaybooksEmpty(v, t) {
  const row = renderSetupRow(v, t, "playbooks", "sys-pb-empty");
  return v_flex()
    .id("sys-pb-empty")
    .w_full()
    .gap(8)
    .child(div().text_size(typeScale().body).text_color(t.muted).child("No playbooks reported yet."))
    .when(Boolean(row), (el) => el.child(row));
}

/** Playbooks: "what runs, and when?" — filters, Steer presets pinned, workspace groups. */
export function renderPlaybooksView(v, t, { columns = 2, nowMs = Date.now() } = {}) {
  const sc = semanticColors(t);
  const data = v.system.data;
  const s = v.system;
  const routines = data ? systemRoutines(data) : null;
  const allPresets = data ? presetViews(data, s.presetPending) : [];
  const onDemandN = (routines || []).filter((r) => routineTrigger(r) === "on-demand").length;
  const total = (routines || []).length + allPresets.length;
  const strip = data ? `${total} playbook${total === 1 ? "" : "s"}${onDemandN ? ` · ${onDemandN} on demand` : ""}` : "";
  const root = systemShell(v, t, sc, "Playbooks", strip);
  if (!data) return root;
  const filter = s.playbookFilter;
  const presets = playbookPresetsVisible(filter) ? allPresets : [];
  const groups = playbookGroups(routines || [], { teamOrder: (v.workspaces || []).map((w) => w?.id), filter, workspaces: v.workspaces || [] });
  root.child(renderPlaybookFilters(v, t));
  if (routines !== null || allPresets.length) {
    if (!presets.length && !groups.length) {
      if (total) return root.child(div().id("sys-pb-empty").text_size(typeScale().body).text_color(t.muted).child("Nothing matches this filter."));
      return root.child(renderPlaybooksEmpty(v, t));
    }
    return root.child(renderPlaybookRows(v, t, sc, { presets, groups, nowMs }));
  }
  // Older server (no routines[] / presets): its Routines tiles, read-only with "Steer routine".
  const tiles = machineTileGroups(data, []);
  const g = tiles.find((x) => x.id === "routines");
  if (!g) return root.child(renderPlaybooksEmpty(v, t));
  return root.child(renderTileGroup(v, t, sc, g, columns, tileElementIds(tiles)));
}

/** One System segment for a surface ("mission" or "drawer"), with width-aware columns. */
export function renderSystemSegment(v, t, { surface = "drawer", segment = "", nowSec = Date.now() / 1000 } = {}) {
  const seg = systemSegmentFromView(segment) || systemSegmentFromView(v.system.segment) || "live";
  // Mission Control can fall back on the Steer block width until the System body reports its own.
  const width = v.system.width || (surface === "mission" ? Number(v.missionWidth) || 0 : 0);
  if (seg === "playbooks" && v.system.inspector) return renderRoutineInspector(v, t, { surface, nowMs: nowSec * 1000 });
  if (seg === "playbooks") return renderPlaybooksView(v, t, { columns: tileGridColumns(surface, width), nowMs: nowSec * 1000 });
  const columns = liveColumns(surface, width);
  // Expanded tiles live in column A: size their grid by that column's width.
  const colW = surface === "mission" && width > 0 && columns >= 2 ? Math.floor((width - 24 - 12) / 2) : width;
  const tileColumns = surface === "mission" && colW > 0 ? Math.min(2, tileGridColumns("mission", colW)) : tileGridColumns(surface, width);
  return renderLiveView(v, t, { columns, tileColumns, nowSec });
}

/** Pre-#4 entry point, kept for callers: columns >= 2 means Mission Control. */
export function renderSystemView(v, t, { columns = 1, nowSec = Date.now() / 1000, segment = "" } = {}) {
  return renderSystemSegment(v, t, { surface: columns >= 2 ? "mission" : "drawer", segment, nowSec });
}
