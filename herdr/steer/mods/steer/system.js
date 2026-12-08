// System = Fleet | Machine (Issue #4): GET /api/system (?refresh=1 on manual Refresh), at parity
// with the PWA System sheet.
//
//   Fleet   — fleet-scoped alert pills · Active Alerts (Open card, Sentry ↗, Ask agent to close in
//             Sentry) · Team Pulse (1-tap Catch me up) · team cards + Inactive & parked teams
//             (desktop bonus: click a live agent to focus it)
//   Machine — machine-scoped alert pills · uniform tile grid from /api/system tiles[] (Capacity,
//             Host, Routines, Watchers, Steer service, Other boxes); older servers without tiles[] get the
//             legacy Subscription Pools + Host Vitals cards. Routines become Steer presets + workspace
//             hairline rows when the server sends routine_presets[] / routines[] (routines.js), and a
//             row opens the Routine Inspector in place of the Machine view.
//
// Column counts follow the measured width so no column or tile drops under ~140px: Mission Fleet
// is 1 / 2 / 3 columns (520 / 1200), Machine tiles 1-4 (tileGridColumns); the drawer shows one
// segment at a time above a pinned Fleet | Machine switch (the phone's grammar). Every
// legacy sys-* id survives. Bars are 20 native segments; every color comes from theme(). render()
// is pure: tile toggles and segment switches happen in click handlers only.

import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { run } from "herdr";
import {
  BADGE_CODE_RE,
  catchupButtonState,
  collectActiveAlerts,
  fleetByTeam,
  fleetStripSummary,
  incidentWatchLine,
  machineStripParts,
  machineStripSummary,
  machineTileGroups,
  meterLevel,
  normalizeTileAction,
  poolRow,
  prepareIdleAgents,
  pulseChip,
  pulseSummaryLine,
  scopeAlerts,
  systemLandingSegment,
  tileGridColumns,
} from "./steer_core.js";
import {
  actionButton,
  findAgentTarget,
  iconEl,
  liveAgentCandidates,
  openExternalUrl,
  pill,
  relativeTime,
  safeHttpUrl,
  semanticColors,
  tint,
  typeScale,
  workspaceLabel,
} from "./ui.js";
import { presetViews, renderRoutineInspector, renderRoutineRows, systemRoutines } from "./routines.js";

export const METER_SEGMENTS = 20;

export const SYSTEM_SEGMENTS = Object.freeze(["fleet", "machine"]);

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
    segment: "fleet",
    lastSegment: "",
    autoLand: false,
    openTiles: new Set(),
    width: 0,
    // Routine Inspector ({ owner, id, seq, routine, loading, error, detail }) and in-flight preset
    // patches (id -> {enabled?, slot?}); presetsSeq = the System poll a preset PUT response is newer than.
    inspector: null,
    inspectorSeq: 0,
    presetPending: new Map(),
    presetsSeq: 0,
    manualRefreshState: "idle",
    manualRefreshSeq: 0,
  };
}

/** Smart landing for the "system" alias: the alerting job, else the last explicit pick, else Fleet. */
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
      s.error = "";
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

/** Desktop bonus: focus the live Herdr terminal of a fleet agent (by its role name). */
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

export function renderMeter(t, sc, id, pct, level, pacePct = null, segments = METER_SEGMENTS) {
  const count = Math.max(4, Math.min(METER_SEGMENTS, Number(segments) || METER_SEGMENTS));
  const n = Math.max(0, Math.min(100, Number(pct) || 0));
  const filled = Math.round((n / 100) * count);
  const color = levelColor(t, sc, level);
  const hasPace = typeof pacePct === "number" && Number.isFinite(pacePct);
  const paceAt = hasPace ? Math.max(0, Math.min(count, Math.round((Math.max(0, Math.min(100, pacePct)) / 100) * count))) : -1;
  const segs = [];
  for (let i = 0; i < count; i++) {
    if (hasPace && i === paceAt) {
      segs.push(div().w(2).h(8).bg(t.foreground).flex_none());
    }
    // Crisp square segments (Dither .tile-fill), never rounded pills.
    segs.push(div().flex_1().h(4).bg(i < filled ? color : t.raised));
  }
  if (hasPace && paceAt === count) {
    segs.push(div().w(2).h(8).bg(t.foreground).flex_none());
  }
  return h_flex().id(id).w_full().items_center().gap(2).children(segs);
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
          .h(4)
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
      .child(div().text_size(ts.pill).text_color(level === "crit" ? sc.alertUrgent : level === "warn" ? sc.alertWatch : t.muted).flex_none().child(sub)),
  );
  if (pct !== null) row.child(renderMeter(t, sc, `${id}-meter`, pct, level));
  return row;
}

function renderAlertPills(t, sc, list, id = "sys-alert-pills") {
  if (!list.length) return null;
  const ts = typeScale();
  return h_flex().id(id).flex_wrap().gap(4).children(
    list.map((a) => {
      const crit = a.level === "crit";
      const color = crit ? sc.alertUrgent : sc.alertWatch;
      return h_flex()
        .px(8)
        .py(4)
        .rounded(999)
        .bg(tint(color, "1c"))
        .border_1()
        .border_color(tint(color, "55"))
        .child(div().text_size(ts.pill).font_semibold().text_color(color).child(a.text));
    }),
  );
}

function renderActiveAlerts(v, t, sc, data) {
  const list = collectActiveAlerts(data?.incident_watch);
  if (!list.length) return null;
  const el = card(t, "sys-active-alerts", "Active Alerts", `${list.length} open`);
  el.children(
    list.map((a, idx) => {
      const urgent = a.severity_label === "urgent";
      const color = urgent ? sc.alertUrgent : sc.alertWatch;
      const sc0 = String(a.steer_card_code || "").trim().toUpperCase();
      const code = BADGE_CODE_RE.test(sc0) ? sc0 : "";
      const permalink = safeHttpUrl(a.permalink);
      const metrics = [];
      const users = Number(a.user_count) || 0;
      const events = Number(a.count) || 0;
      if (users) metrics.push(`${users} ${users === 1 ? "user" : "users"}`);
      if (events) metrics.push(`${events} ${events === 1 ? "event" : "events"}`);
      if (a.last_seen) metrics.push(relativeTime(a.last_seen));
      const actions = h_flex().gap(4).flex_wrap();
      if (code) {
        actions.child(actionButton(t, { id: `sys-alert-open-${idx}`, label: "Open card", variant: "secondary", onClick: (_e, cx) => v.openCardFromSystem(code, cx) }));
      }
      if (permalink) {
        actions.child(actionButton(t, { id: `sys-alert-sentry-${idx}`, label: "Sentry ↗", icon: "external-link", variant: "subtle", onClick: () => openExternalUrl(permalink) }));
      }
      if (code) {
        actions.child(actionButton(t, {
          id: `sys-alert-close-${idx}`,
          label: v.busyCode === code ? "Requesting…" : "Ask agent to close in Sentry",
          variant: "danger",
          disabled: v.busyCode === code,
          onClick: (_e, cx) => v.handleAlertCloseout({ code }, cx),
        }));
      }
      return h_flex()
        .id(`sys-alert-${idx}`)
        .w_full()
        .items_stretch()
        .gap(8)
        .child(div().w(3).rounded(2).bg(color).flex_none())
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(4)
            .child(
              h_flex()
                .gap(8)
                .items_center()
                .child(div().text_size(typeScale().sub).font_semibold().text_color(t.foreground).child(String(a.business_label || a.business || "")))
                .child(div().text_size(typeScale().pill).font_semibold().text_color(color).child(urgent ? "URGENT" : "WATCH"))
                .child(div().text_size(typeScale().pill).text_color(t.muted).child(String(a.short_id || ""))),
            )
            .when(metrics.length > 0, (e) => e.child(div().text_size(typeScale().pill).text_color(t.muted).child(metrics.join(" · "))))
            .child(actions),
        );
    }),
  );
  return el;
}

function catchupButton(v, t, owner, idPrefix) {
  const st = catchupButtonState(owner, v.catchupCooldowns);
  return actionButton(t, {
    id: `${idPrefix}-catchup-${owner}`,
    label: v.catchupBusy === owner ? "Requesting…" : st.label,
    variant: "subtle",
    disabled: st.cooling || Boolean(v.catchupBusy),
    onClick: (_e, cx) => v.requestWorkspaceCatchup(owner, cx),
  });
}

const PULSE_TONE = Object.freeze({ Waiting: "decision", Moving: "action", Stalled: "urgent", Down: "urgent", Spinning: "watch", Quota: "watch" });

function pulseColor(t, sc, label) {
  const tone = Object.prototype.hasOwnProperty.call(PULSE_TONE, label) ? PULSE_TONE[label] : "muted";
  return tone === "decision" ? sc.decision : tone === "action" ? sc.action : tone === "urgent" ? sc.alertUrgent : tone === "watch" ? sc.alertWatch : t.muted;
}

function renderTeamPulse(v, t, sc, data) {
  const rows = (Array.isArray(data?.pulse) ? data.pulse : []).filter((r) => r && r.owner);
  if (!rows.length) return null;
  const el = card(t, "sys-pulse", "Team Pulse", `${rows.length} ${rows.length === 1 ? "team" : "teams"}`);
  el.children(
    rows.map((row) => {
      const owner = String(row.owner).toLowerCase();
      const chip = pulseChip(row);
      const color = pulseColor(t, sc, chip.label);
      return v_flex()
        .id(`sys-pulse-${owner}`)
        .w_full()
        .gap(4)
        .child(
          h_flex()
            .gap(8)
            .items_center()
            .child(div().size(7).rounded(999).bg(color))
            .child(div().text_size(typeScale().cardTitle).font_semibold().text_color(t.foreground).child(workspaceLabel(owner, v.workspaces)))
            .child(div().text_size(typeScale().pill).font_semibold().text_color(color).child(chip.label))
            .child(div().flex_1())
            .child(catchupButton(v, t, owner, "sys-pulse")),
        )
        .child(div().text_size(typeScale().sub).text_color(t.muted).child(pulseSummaryLine(row)));
    }),
  );
  return el;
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
  const app = a.app === "antigravity" ? "agy" : String(a.app || "");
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
            .when(Boolean(app), (el) => el.child(div().text_size(ts.pill).text_color(t.dim || t.muted).child(app))),
        )
        .when(Boolean(tm), (el) => el.child(chips)),
    )
    .child(
      h_flex()
        .px(8)
        .py(2)
        .rounded(6)
        .bg(tint(color, "1c"))
        .flex_none()
        .child(div().text_size(ts.pill).font_semibold().text_color(color).child(st)),
    );
}

// HS202 (D184) Option C: a quiet 7px recency dot + short tabular age stand in for the DONE pill inside
// the idle / ready drawer. fresh = solid accent, today = solid muted, cold / unknown = hollow muted ring.
function idleRecencyMark(t, sc, row) {
  const dot = div().w(7).h(7).rounded(999).flex_none();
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
  const app = a.app === "antigravity" ? "agy" : String(a.app || "");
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
        .when(Boolean(app), (el) => el.child(div().text_size(ts.pill).text_color(t.dim || t.muted).child(app))),
    )
    .child(idleRecencyMark(t, sc, row));
}

function renderTeamCard(v, t, sc, team, nowSec) {
  const ts = typeScale();
  const header = team.pulse ? pulseChip(team.pulse).label : team.meta;
  const el = card(t, `sys-team-${team.owner}`, team.teamName, header);
  el.child(h_flex().child(catchupButton(v, t, team.owner, "sys-team")));
  if (team.pulse) el.child(div().text_size(ts.sub).text_color(t.muted).child(pulseSummaryLine(team.pulse)));
  else if (team.downNotes.length) el.child(div().text_size(ts.sub).font_semibold().text_color(sc.alertWatch).child(team.downNotes.join(" · ")));
  if (team.live.length) {
    el.children(team.live.map((a) => renderFleetRow(v, t, sc, a, `sys-${team.owner}`)));
  } else {
    el.child(div().text_size(ts.sub).text_color(t.muted).child(team.size && team.quiet.length === team.size ? `All ${team.size} roles ready.` : "No roles active."));
  }
  if (team.quiet.length) {
    const open = v.system.openIdle.has(team.owner);
    const idle = prepareIdleAgents(team.quiet, nowSec);
    const accent = sc.action || t.accent;
    el.child(
      h_flex()
        .id(`sys-idle-toggle-${team.owner}`)
        .justify_between()
        .items_center()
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
    if (open) el.children(idle.rows.map((row) => renderIdleRow(v, t, sc, row, `sys-${team.owner}-idle`)));
  }
  return el;
}

function renderInactive(v, t, sc, teams) {
  if (!teams.length) return null;
  const ts = typeScale();
  const agentsN = teams.reduce((n, g) => n + g.size, 0);
  const open = v.system.inactiveOpen;
  const el = v_flex()
    .id("sys-inactive")
    .w_full()
    .p(12)
    .gap(8)
    .rounded(10)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .id("sys-inactive-toggle")
        .justify_between()
        .items_center()
        .cursor_pointer()
        .on_click((_e, cx) => {
          v.system.inactiveOpen = !v.system.inactiveOpen;
          cx.notify();
        })
        .child(div().text_size(ts.cardTitle).font_semibold().text_color(t.foreground).child(`${open ? "▾" : "▸"} Inactive & parked teams`))
        .child(div().text_size(ts.pill).text_color(t.muted).child(`${teams.length} · ${agentsN}`)),
    );
  if (open) {
    for (const g of teams) {
      el.child(div().text_size(ts.sub).font_semibold().text_color(t.muted).child(g.teamName));
      el.children(g.quiet.concat(g.live).map((a) => renderFleetRow(v, t, sc, a, `sys-inactive-${g.owner}`)));
    }
  }
  return el;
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
      .child(iconEl("terminal", 11, t.muted))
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
      variant: (!s.loading && s.manualRefreshState === "done") ? "subtle" : "secondary",
      activeColor: (!s.loading && s.manualRefreshState === "done") ? (t.done || t.foreground) : null,
      disabled: s.loading || s.manualRefreshState === "loading",
      onClick: (_e, cx) => loadSystem(v, cx, { refresh: true }),
    }));
}

function systemShell(v, t, sc, title, strip, hostParts = null) {
  const ts = typeScale();
  const s = v.system;
  const root = v_flex().id("sys-root").w_full().gap(12).child(systemHeader(v, t, title, strip, hostParts));
  if (s.error) root.child(div().text_size(ts.sub).text_color(sc.alertUrgent).child(s.error));
  if (!s.data) root.child(div().text_size(ts.body).text_color(t.muted).child(s.loading ? "Loading live telemetry…" : "No telemetry yet."));
  return root;
}

/** Fleet columns: the drawer is 1; Mission Control is 1 below 520px, 2 below 1200px, then 3. */
export function fleetColumns(surface, widthPx = 0) {
  if (surface !== "mission") return 1;
  const w = Number(widthPx);
  if (!Number.isFinite(w) || w <= 0) return 2;
  if (w < 520) return 1;
  return w < 1200 ? 2 : 3;
}

/** Fleet: "what are my agents doing, who needs me?" Needs in column A; team cards fill B (and C). */
export function renderFleetView(v, t, { columns = 1, nowSec = Date.now() / 1000 } = {}) {
  const sc = semanticColors(t);
  const data = v.system.data;
  const root = systemShell(v, t, sc, "Fleet", data ? fleetStripSummary(data) : "");
  if (!data) return root;
  const scopes = scopeAlerts(data);
  const teams = fleetByTeam(data.fleet, data.pulse, { teamOrder: (v.workspaces || []).map((w) => w?.id), workspaces: v.workspaces || [] });
  const needs = [
    renderAlertPills(t, sc, scopes.fleet, "sys-alert-pills"),
    renderActiveAlerts(v, t, sc, data),
    renderTeamPulse(v, t, sc, data),
  ].filter(Boolean);
  const fleet = [
    ...teams.active.map((team) => renderTeamCard(v, t, sc, team, nowSec)),
    renderInactive(v, t, sc, teams.inactive),
  ].filter(Boolean);
  if (!needs.length && !fleet.length) {
    root.child(div().text_size(typeScale().body).text_color(t.muted).child("No agents reported yet."));
    return root;
  }
  if (columns >= 2) {
    const grid = h_flex()
      .id("sys-grid")
      .w_full()
      .gap(12)
      .items_start()
      .child(v_flex().id("sys-col-a").flex_1().min_w(0).gap(12).children(needs));
    if (columns >= 3) {
      grid
        .child(v_flex().id("sys-col-b").flex_1().min_w(0).gap(12).children(fleet.filter((_c, i) => i % 2 === 0)))
        .child(v_flex().id("sys-col-c").flex_1().min_w(0).gap(12).children(fleet.filter((_c, i) => i % 2 === 1)));
    } else {
      grid.child(v_flex().id("sys-col-b").flex_1().min_w(0).gap(12).children(fleet));
    }
    return root.child(grid);
  }
  return root.children(needs).children(fleet);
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
  const dot = tile.level === "unknown"
    ? div().size(7).rounded(999).flex_none().border_1().border_color(tone)
    : div().size(7).rounded(999).flex_none().bg(tone);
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
          .child(pill(t, tile.subvalue, { fg: sc.action, bg: tint(sc.action, "1c"), size: ts.pill }))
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

function renderTileGroups(v, t, sc, data, columns, nowMs = Date.now()) {
  const groups = machineTileGroups(data, [mediaCacheTile(v)]);
  const ids = tileElementIds(groups);
  // Parity with the PWA: Steer presets + workspace routines replace the Routines tiles as hairline
  // rows (the group shows even when only presets exist); older servers keep the tile grid.
  const presets = presetViews(data, v.system.presetPending);
  const routines = systemRoutines(data) || [];
  const asRows = presets.length > 0 || routines.length > 0;
  if (asRows && !groups.some((g) => g.id === "routines")) {
    const at = groups.findIndex((g) => g.id === "host");
    groups.splice(at < 0 ? groups.length : at + 1, 0, { id: "routines", label: "Routines", tiles: [] });
  }
  return groups.map((g) => {
    const id = Object.prototype.hasOwnProperty.call(LEGACY_GROUP_IDS, g.id) ? LEGACY_GROUP_IDS[g.id] : `sys-tiles-${g.id}`;
    const rows = asRows && g.id === "routines";
    const count = rows ? presets.length + routines.length : g.tiles.length;
    const el = v_flex()
      .id(id)
      .w_full()
      .gap(8)
      .child(
        h_flex()
          .gap(8)
          .items_center()
          .child(div().text_size(typeScale().pill).font_semibold().text_color(t.muted).child(g.label.toUpperCase()))
          .when(count > 0, (row) => row.child(div().text_size(typeScale().pill).text_color(t.dim || t.muted).child(String(count)))),
      );
    if (rows) return el.child(renderRoutineRows(v, t, sc, { presets, routines, nowMs }));
    if (g.tiles.length) return el.child(renderTileGrid(v, t, sc, g.tiles, columns, ids, g.id));
    return el.child(
      h_flex()
        .id(`sys-tiles-${g.id}-empty`)
        .w_full()
        .p(12)
        .justify_center()
        .rounded(8)
        .border_1()
        .border_color(t.border)
        .child(div().text_size(typeScale().sub).text_color(t.muted).child("No other boxes reporting yet.")),
    );
  });
}

/** Machine: "is my box healthy, how is capacity pacing?" columns: tile grid columns. */
export function renderMachineView(v, t, { columns = 2, nowMs = Date.now() } = {}) {
  const sc = semanticColors(t);
  const data = v.system.data;
  const hostParts = data ? machineStripParts(data) : null;
  const root = systemShell(v, t, sc, "Machine", data ? machineStripSummary(data) : "", hostParts);
  if (!data) return root;
  const scopes = scopeAlerts(data);
  const pills = renderAlertPills(t, sc, scopes.machine, "sys-machine-alert-pills");
  if (pills) root.child(pills);
  if (Array.isArray(data.tiles)) return root.children(renderTileGroups(v, t, sc, data, Math.max(1, columns), nowMs));
  // Older server (no tiles[]): the pre-#4 Pools + Host Vitals cards, unchanged.
  return root.child(renderPools(v, t, sc, data)).child(renderVitals(v, t, sc, data));
}

/** One System segment for a surface ("mission" or "drawer"), with width-aware columns. */
export function renderSystemSegment(v, t, { surface = "drawer", segment = "", nowSec = Date.now() / 1000 } = {}) {
  const seg = segment === "machine" ? "machine" : (segment === "fleet" ? "fleet" : v.system.segment);
  // Mission Control can fall back on the Steer block width until the System body reports its own.
  const width = v.system.width || (surface === "mission" ? Number(v.missionWidth) || 0 : 0);
  if (seg === "machine" && v.system.inspector) return renderRoutineInspector(v, t, { surface, nowMs: nowSec * 1000 });
  if (seg === "machine") return renderMachineView(v, t, { columns: tileGridColumns(surface, width), nowMs: nowSec * 1000 });
  return renderFleetView(v, t, { columns: fleetColumns(surface, width), nowSec });
}

/** Pinned bottom Fleet | Machine switch for the 380px drawer (same grammar as the phone sheet). */
export function renderSystemSegmentBar(v, t) {
  const sc = semanticColors(t);
  const scopes = v.system.data ? scopeAlerts(v.system.data) : { levelFleet: "ok", levelMachine: "ok" };
  const items = [
    { id: "fleet", label: "Fleet", level: scopes.levelFleet },
    { id: "machine", label: "Machine", level: scopes.levelMachine },
  ];
  return h_flex()
    .id("sys-seg-bar")
    .w_full()
    .flex_none()
    .px(12)
    .py(8)
    .bg(t.chrome || t.surface)
    .border_t(1)
    .border_color(t.border)
    .child(
      h_flex()
        .w_full()
        .gap(2)
        .p(2)
        .rounded(8)
        .bg(t.raised)
        .children(items.map((it) => {
          const active = v.system.segment === it.id;
          return h_flex()
            .id(`sys-seg-${it.id}`)
            .flex_1()
            .h(28)
            .gap(8)
            .items_center()
            .justify_center()
            .rounded(6)
            .bg(active ? t.background : t.raised)
            .cursor_pointer()
            .hover((st) => st.bg(active ? t.background : (t.hover || t.selected)))
            .on_click((_e, cx) => v.setSystemSegment(it.id, cx))
            .when(it.level !== "ok", (el) => el.child(div().size(6).rounded(999).bg(it.level === "crit" ? sc.alertUrgent : sc.alertWatch)))
            .child(div().text_size(typeScale().sub).font_semibold().text_color(active ? t.foreground : t.muted).child(it.label));
        })),
    );
}

/** Pre-#4 entry point, kept for callers: columns >= 2 means Mission Control. */
export function renderSystemView(v, t, { columns = 1, nowSec = Date.now() / 1000, segment = "" } = {}) {
  return renderSystemSegment(v, t, { surface: columns >= 2 ? "mission" : "drawer", segment, nowSec });
}
