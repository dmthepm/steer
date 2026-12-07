// System view: GET /api/system (?refresh=1 on manual Refresh) at parity with the PWA's System page.
//
//   System alert pills · Active Alerts (Open card, Sentry ↗, Ask agent to close in Sentry)
//   Team Pulse (1-tap Catch me up) · Subscription Pools (provider marks, bars, reset countdowns)
//   Host Vitals (load, uptime, memory, PSI, swap, disks, Incident Watch)
//   Live Fleet by Team + Inactive & parked teams (desktop bonus: click a live agent to focus it)
//
// Two columns in Mission Control, one in the drawer. Bars are 20 native segments (no percentage
// widths needed); every color comes from theme().

import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { run } from "herdr";
import {
  BADGE_CODE_RE,
  catchupButtonState,
  collectActiveAlerts,
  fleetByTeam,
  incidentWatchLine,
  meterLevel,
  poolRow,
  prepareIdleAgents,
  pulseChip,
  pulseSummaryLine,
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
  workspaceLabel,
} from "./ui.js";

export const METER_SEGMENTS = 20;

export function newSystemState() {
  return { data: null, loading: false, error: "", seq: 0, openIdle: new Set(), inactiveOpen: false, collectedAt: "" };
}

/** Fetch /api/system; `refresh` forces a fresh server-side collection (?refresh=1). */
export function loadSystem(v, cx, { refresh = false } = {}) {
  const api = v.client();
  const s = v.system;
  if (!api || s.loading) return false;
  const seq = ++s.seq;
  s.loading = true;
  cx.notify();
  cx.spawn(async (cx) => {
    try {
      const data = await api.getSystem({ refresh });
      if (v.closed || seq !== s.seq) return;
      s.data = data && typeof data === "object" ? data : null;
      s.error = "";
      const level = String(s.data?.level || "ok");
      v.sysLevel = level === "crit" || level === "warn" ? level : "ok";
      if (typeof v.updateBadge === "function") v.updateBadge();
    } catch (err) {
      if (v.closed || seq !== s.seq) return;
      s.error = err?.message || "System telemetry unavailable.";
    } finally {
      if (!v.closed && seq === s.seq) {
        s.loading = false;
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

function levelColor(t, sc, level) {
  if (level === "crit") return sc.alertUrgent;
  if (level === "warn") return sc.alertWatch;
  return sc.action;
}

export function renderMeter(t, sc, id, pct, level) {
  const n = Math.max(0, Math.min(100, Number(pct) || 0));
  const filled = Math.round((n / 100) * METER_SEGMENTS);
  const color = levelColor(t, sc, level);
  const segs = [];
  for (let i = 0; i < METER_SEGMENTS; i++) {
    segs.push(div().flex_1().h(5).rounded(2).bg(i < filled ? color : t.raised));
  }
  return h_flex().id(id).w_full().gap(2).children(segs);
}

function card(t, id, title, right = "") {
  return v_flex()
    .id(id)
    .w_full()
    .p(11)
    .gap(8)
    .rounded(9)
    .bg(t.background)
    .border_1()
    .border_color(t.border)
    .child(
      h_flex()
        .justify_between()
        .items_center()
        .gap(8)
        .child(div().text_size(12.5).font_semibold().text_color(t.foreground).child(title))
        .when(Boolean(right), (el) => el.child(div().text_size(10.5).text_color(t.muted).truncate().child(right))),
    );
}

function meterRow(t, sc, { id, label, sub, pct = null, level = "", icon = null }) {
  const row = v_flex().id(id).w_full().gap(4).child(
    h_flex()
      .justify_between()
      .items_center()
      .gap(8)
      .child(
        h_flex()
          .gap(6)
          .items_center()
          .min_w(0)
          .when(Boolean(icon), (el) => el.child(iconEl(icon, 13, t.foreground)))
          .child(div().text_size(11.5).font_semibold().text_color(t.foreground).truncate().child(label)),
      )
      .child(div().text_size(10.5).text_color(level === "crit" ? sc.alertUrgent : level === "warn" ? sc.alertWatch : t.muted).flex_none().child(sub)),
  );
  if (pct !== null) row.child(renderMeter(t, sc, `${id}-meter`, pct, level));
  return row;
}

function renderAlertPills(t, sc, data) {
  const alerts = Array.isArray(data?.alerts) ? data.alerts : [];
  if (!alerts.length) return null;
  const levels = Array.isArray(data?.alert_levels) ? data.alert_levels : [];
  return h_flex().id("sys-alert-pills").flex_wrap().gap(5).children(
    alerts.map((a, i) => {
      const crit = levels[i] === "crit";
      const color = crit ? sc.alertUrgent : sc.alertWatch;
      return h_flex()
        .px(8)
        .py(3)
        .rounded(99)
        .bg(tint(color, "1c"))
        .border_1()
        .border_color(tint(color, "55"))
        .child(div().text_size(11).font_semibold().text_color(color).child(String(a || "")));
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
      const actions = h_flex().gap(5).flex_wrap();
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
            .gap(5)
            .child(
              h_flex()
                .gap(6)
                .items_center()
                .child(div().text_size(11.5).font_semibold().text_color(t.foreground).child(String(a.business_label || a.business || "")))
                .child(div().text_size(9.5).font_semibold().text_color(color).child(urgent ? "URGENT" : "WATCH"))
                .child(div().text_size(10.5).text_color(t.muted).child(String(a.short_id || ""))),
            )
            .when(metrics.length > 0, (e) => e.child(div().text_size(10.5).text_color(t.muted).child(metrics.join(" · "))))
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
            .gap(6)
            .items_center()
            .child(div().size(7).rounded(99).bg(color))
            .child(div().text_size(12).font_semibold().text_color(t.foreground).child(workspaceLabel(owner, v.workspaces)))
            .child(div().text_size(10.5).font_semibold().text_color(color).child(chip.label))
            .child(div().flex_1())
            .child(catchupButton(v, t, owner, "sys-pulse")),
        )
        .child(div().text_size(11).text_color(t.muted).child(pulseSummaryLine(row)));
    }),
  );
  return el;
}

function renderPools(v, t, sc, data) {
  const pools = Array.isArray(data?.pools) ? data.pools : [];
  const el = card(t, "sys-pools", "Subscription Pools", relativeTime(data?.collected_at));
  if (!pools.length) return el.child(div().text_size(11).text_color(t.muted).child("No pools reported."));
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
    if (tm.status) chips.child(div().text_size(10.5).text_color(t.muted).child(String(tm.status)));
  }
  const app = a.app === "antigravity" ? "agy" : String(a.app || "");
  return h_flex()
    .id(`${idPrefix}-agent-${a.name}`)
    .w_full()
    .px(8)
    .py(6)
    .gap(8)
    .items_center()
    .rounded(7)
    .bg(t.surface)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover || t.raised))
    .on_click(() => focusFleetAgent(v, a))
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .gap(3)
        .child(
          h_flex()
            .gap(6)
            .items_center()
            .child(div().text_size(11.5).font_semibold().text_color(t.foreground).truncate().child(String(a.display_label || a.name || "")))
            .when(Boolean(app), (el) => el.child(div().text_size(10).text_color(t.dim || t.muted).child(app))),
        )
        .when(Boolean(tm), (el) => el.child(chips)),
    )
    .child(
      h_flex()
        .px(6)
        .py(2)
        .rounded(5)
        .bg(tint(color, "1c"))
        .flex_none()
        .child(div().text_size(10).font_semibold().text_color(color).child(st)),
    );
}

// HS202 (D184) Option C: a quiet 7px recency dot + short tabular age stand in for the DONE pill inside
// the idle / ready drawer. fresh = solid accent, today = solid muted, cold / unknown = hollow muted ring.
function idleRecencyMark(t, sc, row) {
  const dot = div().w(7).h(7).rounded(99).flex_none();
  const accent = sc.action || t.accent;
  const styled = row.tier === "fresh" ? dot.bg(accent)
    : row.tier === "today" ? dot.bg(t.muted)
    : dot.border_1().border_color(row.tier === "unknown" ? (t.dim || t.muted) : t.muted);
  const bright = row.tier === "fresh" || row.tier === "today";
  return h_flex()
    .gap(6)
    .items_center()
    .flex_none()
    .child(styled)
    .child(h_flex().w(26).justify_end().child(
      div().text_size(10.5).font_semibold().text_color(bright ? t.foreground : t.muted).child(row.label),
    ));
}

function renderIdleRow(v, t, sc, row, idPrefix) {
  const a = row.agent;
  const app = a.app === "antigravity" ? "agy" : String(a.app || "");
  const cold = row.tier === "cold";
  return h_flex()
    .id(`${idPrefix}-agent-${a.name}`)
    .w_full()
    .px(8)
    .py(6)
    .gap(8)
    .items_center()
    .rounded(7)
    .bg(t.surface)
    .cursor_pointer()
    .hover((s) => s.bg(t.hover || t.raised))
    .on_click(() => focusFleetAgent(v, a))
    .child(
      h_flex()
        .flex_1()
        .min_w(0)
        .gap(6)
        .items_center()
        .child(div().text_size(11.5).font_semibold().text_color(cold ? t.muted : t.foreground).truncate().child(String(a.display_label || a.name || "")))
        .when(Boolean(app), (el) => el.child(div().text_size(10).text_color(t.dim || t.muted).child(app))),
    )
    .child(idleRecencyMark(t, sc, row));
}

function renderTeamCard(v, t, sc, team, nowSec) {
  const header = team.pulse ? pulseChip(team.pulse).label : team.meta;
  const el = card(t, `sys-team-${team.owner}`, team.teamName, header);
  el.child(h_flex().child(catchupButton(v, t, team.owner, "sys-team")));
  if (team.pulse) el.child(div().text_size(11).text_color(t.muted).child(pulseSummaryLine(team.pulse)));
  else if (team.downNotes.length) el.child(div().text_size(11).font_semibold().text_color(sc.alertWatch).child(team.downNotes.join(" · ")));
  if (team.live.length) {
    el.children(team.live.map((a) => renderFleetRow(v, t, sc, a, `sys-${team.owner}`)));
  } else {
    el.child(div().text_size(11).text_color(t.muted).child(team.size && team.quiet.length === team.size ? `All ${team.size} roles ready.` : "No roles active."));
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
        .child(div().text_size(11).font_semibold().text_color(t.muted).child(`${open ? "▾" : "▸"} ${team.quiet.length} idle / ready`))
        .child(idle.hasRecencyData
          ? div().text_size(10.5).font_semibold().text_color(idle.activeTodayCount > 0 ? accent : (t.dim || t.muted)).child(`${idle.activeTodayCount} active today`)
          : div().text_size(10.5).text_color(t.dim || t.muted).child(open ? "hide" : "show")),
    );
    if (open) el.children(idle.rows.map((row) => renderIdleRow(v, t, sc, row, `sys-${team.owner}-idle`)));
  }
  return el;
}

function renderInactive(v, t, sc, teams) {
  if (!teams.length) return null;
  const agentsN = teams.reduce((n, g) => n + g.size, 0);
  const open = v.system.inactiveOpen;
  const el = v_flex()
    .id("sys-inactive")
    .w_full()
    .p(11)
    .gap(8)
    .rounded(9)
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
        .child(div().text_size(12).font_semibold().text_color(t.foreground).child(`${open ? "▾" : "▸"} Inactive & parked teams`))
        .child(div().text_size(10.5).text_color(t.muted).child(`${teams.length} · ${agentsN}`)),
    );
  if (open) {
    for (const g of teams) {
      el.child(div().text_size(11).font_semibold().text_color(t.muted).child(g.teamName));
      el.children(g.quiet.concat(g.live).map((a) => renderFleetRow(v, t, sc, a, `sys-inactive-${g.owner}`)));
    }
  }
  return el;
}

/** The System dashboard. columns: 2 in Mission Control, 1 in the drawer. */
export function renderSystemView(v, t, { columns = 1, nowSec = Date.now() / 1000 } = {}) {
  const sc = semanticColors(t);
  const s = v.system;
  const data = s.data;
  const root = v_flex().id("sys-root").w_full().gap(10);
  root.child(
    h_flex()
      .w_full()
      .justify_between()
      .items_center()
      .child(
        h_flex()
          .gap(8)
          .items_center()
          .child(div().text_size(13.5).font_bold().text_color(t.foreground).child("System"))
          .child(div().text_size(10.5).text_color(t.muted).child(data?.collected_at ? `Updated ${relativeTime(data.collected_at)}` : "")),
      )
      .child(actionButton(t, {
        id: "sys-refresh",
        label: s.loading ? "Refreshing…" : "Refresh",
        icon: "refresh",
        variant: "secondary",
        disabled: s.loading,
        onClick: (_e, cx) => loadSystem(v, cx, { refresh: true }),
      })),
  );
  if (s.error) root.child(div().text_size(11).text_color(sc.alertUrgent).child(s.error));
  if (!data) {
    root.child(div().text_size(11.5).text_color(t.muted).child(s.loading ? "Loading live telemetry…" : "No telemetry yet."));
    return root;
  }
  const teams = fleetByTeam(data.fleet, data.pulse, { teamOrder: (v.workspaces || []).map((w) => w?.id) });
  const primary = [
    renderAlertPills(t, sc, data),
    renderActiveAlerts(v, t, sc, data),
    renderTeamPulse(v, t, sc, data),
    renderPools(v, t, sc, data),
    renderVitals(v, t, sc, data),
  ].filter(Boolean);
  const fleet = [
    ...teams.active.map((team) => renderTeamCard(v, t, sc, team, nowSec)),
    renderInactive(v, t, sc, teams.inactive),
  ].filter(Boolean);
  if (columns >= 2) {
    return root.child(
      h_flex()
        .id("sys-grid")
        .w_full()
        .gap(10)
        .items_start()
        .child(v_flex().id("sys-col-a").flex_1().min_w(0).gap(10).children(primary))
        .child(v_flex().id("sys-col-b").flex_1().min_w(0).gap(10).children(fleet)),
    );
  }
  return root.children(primary).children(fleet);
}
