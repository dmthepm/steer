// Fleet = Agents | Machine: GET /api/system (?refresh=1 on manual Refresh), at parity with the PWA Fleet page.
// Fleet always opens on Agents (no smart landing).
//
//   Agents  — one card per workspace (activity.js renderAgentsFeed): the team row drawn here (status mark ·
//             name · chevron, "N of M agents · <status> · <quiet for>" and the operator's one priority line; a
//             click expands the priority with its inline editor, the cards waiting on the operator, the
//             working roles and an "N quiet" fold), with that workspace's requests in flight inside the card.
//   Machine — "is the box ok, and what runs on it?": a 2-column vitals band (the primary Capacity pool with
//             its tank + Mem / Disk / Swap / Load slim meters; a click on either column expands the full
//             Capacity / Host tiles), Needs you only while something alerts (fleet + machine, one
//             priority-ordered accordion with named actions and a header bulk audit), a quiet 1-line
//             Watchers · Steer service · Other boxes footer that opens on its own when any of them warns, and
//             Playbooks: Scheduled / On demand filter toggles (none = all), the built-in playbooks pinned on
//             top, then one group per workspace mixing its on-demand playbooks (Catch Up) and scheduled
//             routines (routines.js). A playbook row opens the Routine Inspector in place of Machine. Older
//             servers without tiles[] get the legacy Pools + Host Vitals.
//
// Mission Control lays Machine out in 1 column below 520px, else 2 (vitals · needs · infra | playbooks);
// expanded tiles use tileGridColumns for their column so no tile drops under ~140px. The drawer shows one
// job at a time, picked by the top bar's job bar (no bottom bar). Empty slots offer a 1-click setup row and
// warn / crit rows an `Audit & propose fix` button (prompts.js); healthy surfaces add nothing. Legacy sys-*
// ids survive where the element still exists. Every color comes from theme(). render() is pure: tile toggles,
// filters and tab switches happen in handlers.

import { div } from "gpui-kit";
import { h_flex, v_flex, Input, InputState } from "gpui-base";
import { run } from "herdr";
import {
  alertWorkspace,
  cleanContextRef,
  collectActiveAlerts,
  fleetByTeam,
  fleetStripSummary,
  hostReadingAge,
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
  PRIORITY_MAX_CHARS,
  poolRow,
  routineTrigger,
  storedCardCode,
  teamPriority,
  tileGridColumns,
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
  styledInputField,
  tint,
  typeScale,
  ownerBadge,
  workspaceLabel,
} from "./ui.js";
import { presetViews, renderPlaybookRows, renderRoutineInspector, systemRoutines } from "./routines.js";
import { renderAuditButton, renderSetupRow } from "./prompts.js";

/** Empty tile groups that a 1-click setup prompt can fill (group id → SETUP_PROMPTS slug). */
const GROUP_SETUP_SLUGS = Object.freeze({ other: "other_boxes", watchers: "watchers" });
const GROUP_EMPTY_TEXT = Object.freeze({ other: "No other boxes reporting yet.", watchers: "No watchers reporting yet." });

export const METER_SEGMENTS = 20;

export function newSystemState() {
  return {
    data: null,
    loading: false,
    error: "",
    seq: 0,
    openIdle: new Set(),
    // Agents › team priority line: the one open inline editor ({ owner, input, note }), the team whose save is
    // in flight, the last failed change ({ owner, change }) and saved lines newer than a poll in flight.
    priorityEdit: null,
    priorityBusy: "",
    priorityFailed: null,
    priorityStamps: new Map(),
    collectedAt: "",
    // The Fleet tab Mission or the drawer shows: "agents" | "machine" (Fleet always opens on Agents).
    segment: "agents",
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
    // Machine › Needs you: the stuck-deliveries list is folded until tapped; per-id in-flight keys.
    deliveryBusy: new Set(),
    // HS622: the last /api/system load failed, and the host age the last clock repaint announced ("" = fresh).
    failed: false,
    hostAgeNotified: "",
  };
}

/** HS622: the Machine host reading's freshness ({ stale, ageSec, text }) from the last payload and fetch outcome. */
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
      // A priority saved after this poll started: keep the saved line over the older answer.
      for (const [owner, stamp] of s.priorityStamps) {
        if (seq <= stamp.seq) s.data = withPriority(s.data, owner, stamp.priority);
        else s.priorityStamps.delete(owner);
      }
      s.error = "";
      s.failed = false;
      s.hostAgeNotified = liveHostAge(v).text;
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
  run("pane.focus", { terminal: target.terminal });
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
  // Pre-tiles servers only send raw vitals. Mirror system_tiles.host_tiles here.
  const pLevel = psi?.level === "crit" ? "crit" : psi?.level === "warn" ? "warn" : "";
  const some = Number(psi?.some_avg60) || 0;
  const full = Number(psi?.full_avg60) || 0;
  const useFull = pLevel === "crit" ? some < 20 && full >= 5 : pLevel === "warn" && some < 5 && full >= 1;
  const avg = useFull ? full : some;
  const detail = pLevel ? `${useFull ? "Full" : "Some"} stall · ${pLevel === "crit" ? "high" : "early"}` : "Healthy";
  el.child(meterRow(t, sc, {
    id: "sys-psi",
    label: "Memory pressure (PSI)",
    sub: psi ? `${avg.toFixed(1)}% · ${detail}` : "Unavailable",
    pct: psi ? avg : null,
    level: pLevel,
  }));
  const availPct = ram.avail_pct ?? (ram.used_pct != null ? 100 - ram.used_pct
    : ram.avail_gb != null && ram.total_gb > 0 ? 100 * ram.avail_gb / ram.total_gb : null);
  const stress = pLevel === "crit" || lowRam || (availPct != null && availPct < 15);
  const cold = swap.cold || (psi?.level === "ok" && swap.used_pct >= 50);
  const mild = !cold && !stress && pLevel === "warn" && swap.used_pct >= 85;
  const off = swap.total_gb === 0 && swap.used_pct === 0;
  const usage = `${gb(swap.used_gb)} / ${gb(swap.total_gb)} GB`;
  el.child(meterRow(t, sc, {
    id: "sys-swap",
    label: cold ? "Cold swap" : "Swap",
    sub: swap.used_pct == null ? "Unavailable" : off ? "Off" : cold ? `${usage} (no pressure)`
      : `${swap.used_pct}% · ${mild ? "mild stall" : usage}`,
    pct: off ? null : swap.used_pct ?? null,
    level: mild ? "warn" : !cold && stress ? meterLevel(swap.used_pct) : "",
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

// ---- Live: one Teams hairline list -------------------------------------------------------------
// The same list as the phone, from the same core model (steer_core.fleetByTeam): a closed row is the
// status mark, the team name and a chevron over "N of M agents · <status>" and the operator's one
// priority line; an open row adds the full priority with its editor, the cards the team waits on the
// operator for, its down / stalled / working roles and an "N quiet" fold for the rest.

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

/**
 * The colour of a status mark: amber waits and stalls, red is down, violet works, quiet and unknown stay
 * muted. Amber and red use the theme's AA ink step, so the glyph holds 3:1 on the card and on a hovered row.
 */
function statusMarkColor(t, sc, key) {
  if (key === "waiting_on_you" || key === "stalled") return sc.watchInk;
  if (key === "down") return sc.urgentInk;
  if (key === "working") return sc.rec;
  return t.muted;
}

/** The AA ink of a status word: only a state that needs the operator's eye leaves the muted line. */
function statusInk(t, sc, key) {
  if (key === "waiting_on_you" || key === "stalled") return sc.watchInk;
  if (key === "down") return sc.urgentInk;
  return t.muted;
}

const TEAM_OWNER_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
const TEAM_PAD_PX = 14;
const TEAM_INDENT_PX = 20;

function priorityRow(s, owner) {
  const rows = Array.isArray(s.data?.pulse) ? s.data.pulse : [];
  return rows.find((row) => row && typeof row === "object" && row.owner === owner) || null;
}

/** A copy of the payload with one team's priority replaced by the server's answer (null = cleared). */
function withPriority(data, owner, priority) {
  if (!data || !Array.isArray(data.pulse)) return data;
  return {
    ...data,
    pulse: data.pulse.map((row) => {
      if (!row || typeof row !== "object" || row.owner !== owner) return row;
      const { priority: _old, ...rest } = row;
      return priority && typeof priority === "object" ? { ...rest, priority } : rest;
    }),
  };
}

/** Open the inline priority editor for one team (one editor at a time), seeded with the saved line. */
export function openPriorityEditor(v, owner, cx) {
  const s = v.system;
  if (!TEAM_OWNER_RE.test(String(owner || "")) || s.priorityBusy) return false;
  if (s.priorityEdit) closePriorityEditor(v, cx, { quiet: true });
  const current = teamPriority(priorityRow(s, owner));
  const input = InputState.new({ value: current ? current.text : "", placeholder: "What matters most this week?" });
  s.priorityEdit = { owner, input, note: "" };
  if (s.priorityFailed?.owner === owner) s.priorityFailed = null;
  if (typeof input.focus === "function") input.focus();
  cx.notify();
  return true;
}

/** Cancel: drop the draft and hand the keyboard back to triage. */
export function closePriorityEditor(v, cx, { quiet = false } = {}) {
  const s = v.system;
  const ed = s.priorityEdit;
  if (!ed) return false;
  s.priorityEdit = null;
  if (s.priorityFailed?.owner === ed.owner) s.priorityFailed = null;
  v.restoreTriageFocus?.(ed.input);
  ed.input?.release?.();
  if (!quiet) cx.notify();
  return true;
}

/** Save the open editor's line. An empty line clears a saved priority; a line over the limit stays a draft. */
export function submitPriorityEditor(v, cx) {
  const s = v.system;
  const ed = s.priorityEdit;
  if (!ed || s.priorityBusy) return false;
  const text = String(ed.input?.value?.() || "").replace(/\s+/g, " ").trim();
  if (text.length > PRIORITY_MAX_CHARS) {
    ed.note = `${text.length} of ${PRIORITY_MAX_CHARS} characters. Shorten it to save.`;
    cx.notify();
    return false;
  }
  if (!text && !teamPriority(priorityRow(s, ed.owner))) return closePriorityEditor(v, cx);
  return savePriority(v, ed.owner, { text }, cx);
}

/**
 * Send one priority change ({text} saves, {text: ""} clears, {renew: true} keeps the words and moves
 * the stamp). Only this request writes the line. On failure the draft stays and the row offers Retry.
 */
export function savePriority(v, owner, change, cx) {
  const s = v.system;
  const api = v.client();
  if (!api || s.priorityBusy || !TEAM_OWNER_RE.test(String(owner || ""))) return false;
  s.priorityBusy = owner;
  s.priorityFailed = null;
  if (s.priorityEdit?.owner === owner) s.priorityEdit.note = "";
  cx.notify();
  cx.spawn(async (cx) => {
    try {
      const res = await api.putTeamPriority(owner, change);
      if (v.closed) return;
      const priority = res && typeof res.priority === "object" ? res.priority : null;
      // A poll that started before this answer still carries the old line: keep the saved one over it.
      s.priorityStamps.set(owner, { seq: s.seq, priority });
      s.data = withPriority(s.data, owner, priority);
      if (s.priorityEdit?.owner === owner) closePriorityEditor(v, cx, { quiet: true });
    } catch (err) {
      if (v.closed) return;
      s.priorityFailed = { owner, change };
      if (err?.isAuth && typeof v.handleMutationError === "function") v.handleMutationError(err, "Priority not saved.", cx);
    } finally {
      if (!v.closed) {
        s.priorityBusy = "";
        cx.notify();
      }
    }
  });
  return true;
}

/** Retry the failed change: the same request again (a typed draft stays in the field; Save sends that). */
export function retryPriority(v, owner, cx) {
  const failed = v.system.priorityFailed;
  return failed && failed.owner === owner ? savePriority(v, owner, failed.change, cx) : false;
}

/** Keys in the priority field: Enter saves, Escape cancels; neither reaches the triage router. */
export function onPriorityEditorKey(v, e, cx) {
  const key = String(e?.key ?? e?.keystroke?.key ?? "").toLowerCase();
  if (key !== "enter" && key !== "escape") return false;
  if (key === "enter") submitPriorityEditor(v, cx);
  else closePriorityEditor(v, cx);
  if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
  return true;
}

function quietNameInk(t, sc, tier) {
  if (tier === "today") return sc.body;
  if (tier === "cold") return t.muted;
  return t.foreground;
}

/** One role line: label · vendor · status · ticket or held time. A click focuses the role's terminal. */
function renderRoleRow(v, t, sc, role, idPrefix) {
  const ts = typeScale();
  const a = role.agent;
  const nameInk = role.status.key === "unknown" ? t.muted : quietNameInk(t, sc, role.idleTier);
  const ticketUrl = role.ticketUrl ? safeHttpUrl(role.ticketUrl) : "";
  const row = h_flex()
    .id(`${idPrefix}-agent-${role.name}`)
    .w_full()
    .min_h(30)
    .px(8)
    .gap(8)
    .items_center()
    .rounded(6)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover || t.raised))
    .on_click(() => focusFleetAgent(v, a))
    .child(div().flex_1().min_w(0).text_size(ts.sub).font_semibold().text_color(nameInk).truncate().child(role.label));
  if (role.vendor) row.child(div().flex_none().text_size(ts.pill).text_color(t.muted).child(role.vendor));
  row.child(div().flex_none().text_size(ts.pill).font_semibold().text_color(statusInk(t, sc, role.status.key)).child(role.status.label));
  if (role.meta && ticketUrl) {
    row.child(actionButton(t, { id: `${idPrefix}-ticket-${role.name}`, label: `${role.meta} ↗`, variant: "subtle", compact: true, onClick: () => openExternalUrl(ticketUrl) }));
  } else if (role.meta) {
    let ink = t.muted;
    if (role.isIdleAge && role.idleTier === "fresh") ink = t.foreground;
    if (role.isIdleAge && role.idleTier === "cold") ink = sc.watchInk;
    row.child(div().id(`${idPrefix}-meta-${role.name}`).flex_none().text_size(ts.pill).text_color(ink).child(role.meta));
  }
  return row;
}

/** The inline editor: one line, Save / Cancel / Clear. The draft survives every re-render and a failed save. */
function renderPriorityEditor(v, t, sc, team) {
  const ts = typeScale();
  const s = v.system;
  const ed = s.priorityEdit;
  const busy = s.priorityBusy === team.owner;
  const el = v_flex()
    .id(`sys-team-priority-editor-${team.owner}`)
    .w_full()
    .gap(8)
    .on_key_down((e, cx) => onPriorityEditorKey(v, e, cx))
    .child(styledInputField(t, Input.new(ed.input), { height: 34 }))
    .child(div().text_size(ts.sub).text_color(t.muted).child("Shared with the team on save, wakes and replies."))
    .child(
      h_flex()
        .gap(8)
        .items_center()
        .child(actionButton(t, { id: `sys-team-priority-save-${team.owner}`, label: busy ? "Saving…" : "Save", variant: "primary", compact: true, disabled: Boolean(s.priorityBusy), onClick: (_e, cx) => submitPriorityEditor(v, cx) }))
        .child(actionButton(t, { id: `sys-team-priority-cancel-${team.owner}`, label: "Cancel", variant: "quiet", compact: true, disabled: busy, onClick: (_e, cx) => closePriorityEditor(v, cx) }))
        .when(Boolean(team.priority), (row) => row.child(actionButton(t, { id: `sys-team-priority-clear-${team.owner}`, label: "Clear", variant: "quiet", compact: true, disabled: Boolean(s.priorityBusy), onClick: (_e, cx) => savePriority(v, team.owner, { text: "" }, cx) }))),
    );
  if (ed.note) el.child(div().id(`sys-team-priority-note-${team.owner}`).text_size(ts.sub).text_color(sc.watchInk).child(ed.note));
  return el;
}

/** "Couldn't save. Retry": shown under the editor or the priority actions until a save lands. */
function renderPriorityFailed(v, t, sc, owner) {
  return h_flex()
    .id(`sys-team-priority-failed-${owner}`)
    .gap(8)
    .items_center()
    .child(div().text_size(typeScale().sub).font_semibold().text_color(sc.urgentInk).child("Couldn’t save."))
    .child(actionButton(t, { id: `sys-team-priority-retry-${owner}`, label: "Retry", variant: "subtle", compact: true, disabled: Boolean(v.system.priorityBusy), onClick: (_e, cx) => retryPriority(v, owner, cx) }));
}

/** Expanded team, in order: priority + its actions, waiting cards, down / stalled / working roles, N quiet. */
function renderTeamBody(v, t, sc, team) {
  const ts = typeScale();
  const s = v.system;
  const pr = team.priority;
  const editing = s.priorityEdit?.owner === team.owner;
  const body = v_flex().id(`sys-team-body-${team.owner}`).w_full().gap(8).pl(TEAM_PAD_PX + TEAM_INDENT_PX).pr(TEAM_PAD_PX).pb(10);
  if (pr && !editing) {
    body.child(
      h_flex()
        .id(`sys-team-priority-full-${team.owner}`)
        .w_full()
        .gap(8)
        .items_start()
        .child(div().flex_1().min_w(0).text_size(ts.body).text_color(pr.dim ? t.muted : t.foreground).child(pr.text))
        .when(Boolean(pr.ageText), (row) => row.child(div().flex_none().text_size(ts.pill).text_color(t.muted).child(pr.ageText))),
    );
  }
  if (editing) {
    body.child(renderPriorityEditor(v, t, sc, team));
  } else {
    const busy = s.priorityBusy === team.owner;
    body.child(
      h_flex()
        .id(`sys-team-priority-actions-${team.owner}`)
        .gap(8)
        .items_center()
        .child(actionButton(t, { id: `sys-team-priority-edit-${team.owner}`, label: pr ? "Edit priority" : "Add priority", variant: "subtle", compact: true, disabled: Boolean(s.priorityBusy), onClick: (_e, cx) => openPriorityEditor(v, team.owner, cx) }))
        .when(Boolean(pr && pr.renewable), (row) => row.child(actionButton(t, { id: `sys-team-priority-keep-${team.owner}`, label: busy ? "Saving…" : "Keep this week", variant: "subtle", compact: true, disabled: Boolean(s.priorityBusy), onClick: (_e, cx) => savePriority(v, team.owner, { renew: true }, cx) }))),
    );
  }
  if (s.priorityFailed?.owner === team.owner) body.child(renderPriorityFailed(v, t, sc, team.owner));
  if (team.cards.length || team.incident) {
    const cards = v_flex().id(`sys-team-cards-${team.owner}`).w_full().pt(4).border_t(1).border_color(t.border);
    if (team.incident) cards.child(renderTeamIncidentRow(v, t, sc, team));
    cards.children(team.cards.map((card) => h_flex()
      .id(`sys-team-card-${team.owner}-${card.code}`)
      .w_full()
      .min_h(30)
      .px(8)
      .gap(8)
      .items_center()
      .rounded(6)
      .cursor_pointer()
      .hover((st) => st.bg(t.hover || t.raised))
      // The card is this team's: a click opens (workspace, code), never the code alone.
      .on_click((_e, cx) => v.openCardFromSystem(card.code, cx, card.owner))
      .child(div().flex_1().min_w(0).text_size(ts.sub).font_semibold().text_color(card.snoozed ? t.muted : t.foreground).truncate().child(card.text))
      .child(div().flex_none().text_size(ts.pill).text_color(t.muted).child(card.snoozed ? `${card.code} · snoozed` : card.code))));
    if (team.moreCards) cards.child(div().id(`sys-team-cards-more-${team.owner}`).px(8).text_size(ts.pill).text_color(t.muted).child(`+${team.moreCards} more on the deck`));
    body.child(cards);
  }
  const unknownRoles = Array.isArray(team.unknown) ? team.unknown : [];
  const foldedRoles = [...team.quiet, ...unknownRoles];
  if (team.active.length || foldedRoles.length) {
    const roles = v_flex().id(`sys-team-roles-${team.owner}`).w_full().pt(4).border_t(1).border_color(t.border);
    roles.children(team.active.map((role) => renderRoleRow(v, t, sc, role, `sys-${team.owner}`)));
    if (foldedRoles.length) {
      const open = s.openIdle.has(team.owner);
      const foldLabel = [
        team.quiet.length ? `${team.quiet.length} quiet` : "",
        unknownRoles.length ? `${unknownRoles.length} unverified` : "",
      ].filter(Boolean).join(" · ");
      roles.child(
        h_flex()
          .id(`sys-idle-toggle-${team.owner}`)
          .w_full()
          .min_h(30)
          .px(8)
          .justify_between()
          .items_center()
          .rounded(6)
          .cursor_pointer()
          .hover((st) => st.bg(t.hover || t.raised))
          .on_click((_e, cx) => {
            if (open) s.openIdle.delete(team.owner);
            else s.openIdle.add(team.owner);
            cx.notify();
          })
          .child(div().text_size(ts.sub).font_semibold().text_color(t.muted).child(foldLabel))
          .child(div().flex_none().text_size(ts.sub).text_color(t.muted).child(open ? "⌄" : "›")),
      );
      if (open) roles.children(foldedRoles.map((role) => renderRoleRow(v, t, sc, role, `sys-${team.owner}-idle`)));
    }
    body.child(roles);
  }
  return body;
}

/** A team's Incident Watch alert (steer_core teamIncident): its bar colour and AA ink. */
function incidentColors(sc, inc) {
  return inc.level === "crit" ? { bar: sc.alertUrgent, ink: sc.urgentInk } : { bar: sc.alertWatch, ink: sc.watchInk };
}

/** The calm badge on a team's face while it has an alert: a 6px dot and "1 watch alert" on the badge tint. */
function renderTeamIncidentBadge(sc, team) {
  const { bar, ink } = incidentColors(sc, team.incident);
  return h_flex().id(`sys-team-incident-${team.owner}`).flex_none().gap(5).items_center().px(7).py(1).rounded(999).bg(sc.badgeBg(bar))
    .child(div().size(6).rounded(999).flex_none().bg(bar))
    .child(div().text_size(typeScale().pill).font_semibold().text_color(ink).child(team.incident.label));
}

/**
 * Open a team's alert: its own card (this workspace's, never the code alone) when exactly one alert has one,
 * else Machine with that team's first alert open in Needs you.
 */
export function openTeamIncident(v, team, cx) {
  const inc = team.incident;
  if (!inc) return;
  if (inc.total === 1 && inc.firstCardCode) return v.openCardFromSystem(inc.firstCardCode, cx, team.owner);
  const row = needsYouModel(v.system.data).rows.find((r) => r.incident && r.incident.business === team.owner);
  if (row && !v.system.openTiles.has(row.key)) toggleNeedsRow(v, row.id, cx);
  v.setMissionView("machine", cx);
}

/** One hairline row with the team's cards: the alert, coloured by severity, that opens it. */
function renderTeamIncidentRow(v, t, sc, team) {
  const ts = typeScale();
  const inc = team.incident;
  const { bar, ink } = incidentColors(sc, inc);
  return h_flex()
    .id(`sys-team-incident-row-${team.owner}`)
    .w_full()
    .min_h(30)
    .px(8)
    .gap(8)
    .items_center()
    .rounded(6)
    .cursor_pointer()
    .hover((st) => st.bg(t.hover || t.raised))
    .on_click((_e, cx) => openTeamIncident(v, team, cx))
    .child(div().size(6).rounded(999).flex_none().bg(bar))
    .child(div().flex_1().min_w(0).text_size(ts.sub).font_semibold().text_color(ink).truncate().child(inc.label))
    .child(div().flex_none().text_size(ts.pill).text_color(t.muted).child(inc.total === 1 && inc.firstCardCode ? inc.firstCardCode : "Needs you ›"));
}

/**
 * One team row. The whole face (mark · name · chevron, the count and status line, the priority line),
 * edge to edge and at least 58px tall, is the disclosure: a click opens or closes the row in place, and
 * nothing on the face is its own action.
 */
export function renderTeamRow(v, t, sc, team, idx) {
  const ts = typeScale();
  const key = `team:${team.owner}`;
  const open = v.system.openTiles.has(key);
  const st = team.status;
  const nameInk = open ? t.foreground : quietNameInk(t, sc, team.quietTier);
  const pr = team.priority;
  const face = v_flex()
    .id(`sys-team-head-${team.owner}`)
    .w_full()
    .min_h(58)
    .px(TEAM_PAD_PX)
    .py(10)
    .gap(2)
    .justify_center()
    .cursor_pointer()
    .hover((s) => s.bg(t.hover || t.raised))
    .on_click((_e, cx) => {
      // Folding the row drops its open editor: no text field stays live off screen.
      if (open && v.system.priorityEdit?.owner === team.owner) closePriorityEditor(v, cx, { quiet: true });
      toggleTile(v, key, cx);
    })
    .child(
      h_flex()
        .w_full()
        .gap(8)
        .items_center()
        .child(h_flex().id(`sys-team-dot-${team.owner}`).w(12).flex_none().justify_center()
          .child(div().text_size(ts.body).font_bold().text_color(statusMarkColor(t, sc, st.key)).child(st.mark)))
        .child(h_flex().flex_1().min_w(0).child(team.isSystem
          ? ownerBadge({ ...t, foreground: nameInk }, team.owner, v.workspaces || [], { size: ts.body, id: `sys-team-mark-${team.owner}` })
          : div().min_w(0).text_size(ts.body).font_semibold().text_color(nameInk).truncate().child(team.teamName)))
        .when(Boolean(team.incident), (el) => el.child(renderTeamIncidentBadge(sc, team)))
        .child(div().id(`sys-team-chev-${team.owner}`).flex_none().text_size(ts.body).text_color(t.muted).child(open ? "⌄" : "›")),
    )
    .child(
      h_flex()
        .id(`sys-team-line-${team.owner}`)
        .w_full()
        .pl(TEAM_INDENT_PX)
        .min_w(0)
        .child(div().min_w(0).text_size(ts.sub).text_color(t.muted).truncate().child(team.line)),
    );
  // Closed: the priority is one ellipsized line with its age at the right, and it leaves at 14 days.
  if (pr && !open && !pr.hidden) {
    face.child(
      h_flex()
        .id(`sys-team-priority-${team.owner}`)
        .w_full()
        .pl(TEAM_INDENT_PX)
        .gap(8)
        .items_center()
        .child(div().flex_1().min_w(0).text_size(ts.sub).text_color(pr.dim ? t.muted : t.foreground).truncate().child(pr.text))
        .when(Boolean(pr.ageText), (row) => row.child(div().flex_none().text_size(ts.pill).text_color(t.muted).child(pr.ageText))),
    );
  }
  return v_flex()
    .id(`sys-team-${team.owner}`)
    .w_full()
    .min_h(58)
    .when(idx > 0, (el) => el.border_t(1).border_color(t.border))
    .child(face)
    .when(open, (el) => el.child(renderTeamBody(v, t, sc, team)));
}

/**
 * Agents' teams, worst state first, then by name (the System row keeps its mark and sorts like the rest). A snapshot
 * that is stale or failed to load reads as a dash with its age on every row: nothing is inferred from silence.
 */
export function fleetTeams(v, nowSec = Date.now() / 1000) {
  const data = v.system.data;
  if (!data) return { teams: [], activeCount: 0, reported: false };
  const age = liveHostAge(v, nowSec * 1000);
  return fleetByTeam(data.fleet, data.pulse, {
    teamOrder: (v.workspaces || []).map((w) => w?.id), workspaces: v.workspaces || [], nowSec,
    staleAgeSec: age.stale ? (age.ageSec === null ? NaN : age.ageSec) : null,
  });
}

export { sectionLabel as fleetSectionLabel };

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

/** Machine columns: the drawer is 1; Mission Control is 1 below 520px, then 2 (vitals · needs · infra | playbooks). */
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
    // The fold row always names its section; a loud tile rides below as its own row (never the fold label).
    .child(div().flex_1().min_w(0).text_size(ts.sub).font_semibold().text_color(loud ? t.foreground : t.muted).truncate().child(sum.label || "Watchers · Service · Boxes"))
    .when(!loud && Boolean(sum.status), (el) => el.child(div().flex_none().text_size(ts.pill).text_color(t.muted).child(sum.status)))
    .child(div().flex_none().text_size(ts.pill).text_color(t.dim || t.muted).child(open ? "▾" : "▸"));
  const el = v_flex().id("sys-infra-sec").w_full().gap(12).child(row);
  if (loud && sum.alert) {
    // Tapping the alert opens the section (never folds it) so the tile it names is in view.
    el.child(
      h_flex()
        .id("sys-infra-alert")
        .w_full()
        .px(12)
        .py(8)
        .items_center()
        .rounded(8)
        .bg(tint(color, "14"))
        .cursor_pointer()
        .hover((st) => st.bg(t.hover || t.raised))
        .on_click((_e, cx) => {
          if (v.system.openTiles.has(BAND_INFRA_HIDE)) toggleTile(v, BAND_INFRA_HIDE, cx);
        })
        .child(div().flex_1().min_w(0).text_size(ts.sub).font_semibold().text_color(sum.level === "crit" ? sc.urgentInk : sc.watchInk).truncate().child(sum.alert)),
    );
  }
  if (open) {
    el.children(sum.groups.map((g) => renderTileGroup(v, t, sc, g, columns, ids)));
    // No watcher has ever reported: the unfolded footer offers the 1-click watchers setup.
    if (!sum.groups.some((g) => g.id === "watchers")) el.child(renderTileGroup(v, t, sc, { id: "watchers", label: "Watchers", tiles: [] }, columns, ids));
  }
  return el;
}

/** No teams reported: the quiet line plus a 1-click setup row. */
export function renderTeamsEmpty(v, t) {
  const row = renderSetupRow(v, t, "teams", "sys-teams-empty");
  return v_flex()
    .id("sys-teams-empty")
    .w_full()
    .gap(8)
    .child(div().text_size(typeScale().body).text_color(t.muted).child("No agents reported yet."))
    .when(Boolean(row), (el) => el.child(row));
}

/**
 * Machine: "is the box ok, and what runs on it?" — vitals band, Needs you (only while alerting), the infra
 * footer, then Playbooks (a second column on a wide Mission Control).
 */
export function renderMachineView(v, t, { columns = 1, tileColumns = 2, playbookColumns = 2, nowSec = Date.now() / 1000 } = {}) {
  const sc = semanticColors(t);
  const data = v.system.data;
  const strip = data ? [Array.isArray(data.tiles) ? machineStripSummary(data) : "", fleetStripSummary(data)].filter(Boolean).join(" · ") : "";
  const root = systemShell(v, t, sc, "Machine", strip);
  if (!data) return root;
  // HS622: a host reading past 120s (or a failed load) blanks the host rows and names its age.
  const age = liveHostAge(v, nowSec * 1000);
  const colA = [];
  if (Array.isArray(data.tiles)) {
    const groups = machineTileGroups(data, [mediaCacheTile(v)]);
    const ids = tileElementIds(groups);
    // The host column is headed by the machine's own name (a machine place, never a team).
    colA.push(renderVitalsBand(v, t, sc, liveVitals(groups, { hostStale: age.stale }), machineStripParts(data).host, age.text));
    for (const [key, gid] of [[BAND_CAPACITY, "capacity"], [BAND_HOST, "host"]]) {
      const g = groups.find((x) => x.id === gid);
      if (g && v.system.openTiles.has(key)) colA.push(renderTileGroup(v, t, sc, gid === "host" && age.stale ? blankHostGroup(g) : g, tileColumns, ids));
    }
    const needs = renderNeedsYou(v, t, sc, data);
    if (needs) colA.push(needs);
    colA.push(renderInfraFooter(v, t, sc, groups, tileColumns, ids));
  } else {
    // Older server (no tiles[]): the pre-tile Pools + Host Vitals cards stand in for the band.
    colA.push(renderPools(v, t, sc, data), renderVitals(v, t, sc, data));
    const needs = renderNeedsYou(v, t, sc, data);
    if (needs) colA.push(needs);
  }
  const playbooks = renderPlaybooksSection(v, t, { columns: playbookColumns, nowMs: nowSec * 1000 });
  if (columns >= 2) {
    return root.child(
      h_flex()
        .id("sys-grid")
        .w_full()
        .gap(12)
        .items_start()
        .child(v_flex().id("sys-col-a").flex_1().min_w(0).gap(12).children(colA.filter(Boolean)))
        .child(v_flex().id("sys-col-b").flex_1().min_w(0).gap(12).child(playbooks)),
    );
  }
  return root.children(colA.filter(Boolean)).child(playbooks);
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

/** Machine › Playbooks: "what runs, and when?" — filters, Steer presets pinned, workspace groups. */
export function renderPlaybooksSection(v, t, { columns = 2, nowMs = Date.now() } = {}) {
  const sc = semanticColors(t);
  const data = v.system.data;
  const s = v.system;
  const routines = data ? systemRoutines(data) : null;
  const allPresets = data ? presetViews(data, s.presetPending) : [];
  const onDemandN = (routines || []).filter((r) => routineTrigger(r) === "on-demand").length;
  const total = (routines || []).length + allPresets.length;
  const root = v_flex()
    .id("sys-playbooks")
    .w_full()
    .gap(8)
    .child(sectionLabel(t, "sys-playbooks-h", "Playbooks", data ? `${total}${onDemandN ? ` · ${onDemandN} on demand` : ""}` : ""));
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

/** Machine for a surface ("mission" or "drawer"), with width-aware columns; the Routine Inspector replaces it. */
export function renderSystemSegment(v, t, { surface = "drawer", nowSec = Date.now() / 1000 } = {}) {
  // Mission Control can fall back on the Steer block width until the System body reports its own.
  const width = v.system.width || (surface === "mission" ? Number(v.missionWidth) || 0 : 0);
  if (v.system.inspector) return renderRoutineInspector(v, t, { surface, nowMs: nowSec * 1000 });
  const columns = liveColumns(surface, width);
  // Expanded tiles and playbook tiles each get one column's width.
  const colW = surface === "mission" && width > 0 && columns >= 2 ? Math.floor((width - 24 - 12) / 2) : width;
  const tileColumns = surface === "mission" && colW > 0 ? Math.min(2, tileGridColumns("mission", colW)) : tileGridColumns(surface, width);
  return renderMachineView(v, t, { columns, tileColumns, playbookColumns: tileColumns, nowSec });
}

/** Pre-#4 entry point, kept for callers: columns >= 2 means Mission Control. */
export function renderSystemView(v, t, { columns = 1, nowSec = Date.now() / 1000 } = {}) {
  return renderSystemSegment(v, t, { surface: columns >= 2 ? "mission" : "drawer", nowSec });
}
