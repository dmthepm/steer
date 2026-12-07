// Steer sidebar for the Steer layout: spaces and agents with live Steer badges.
//
// One mod, three layout slots (props.section): "top" (brand + fold button), "spaces" and
// "agents". It works in BOTH sidebar states:
//   expanded (>=160px): rows with names and a right-aligned Steer pill (urgent red, action
//     cobalt, neutral count) or an agent card-count indicator;
//   collapsed icon-only rail (<160px, the folded 44px rail): a 28px mark per space/agent with
//     a corner dot or tiny count overlaid on its top-right, never truncated text.
// The width comes from on_size_change (and the layout's sidebar size before the first layout).
//
// Badges come only from the non-secret shared("steer.badge"). Clicking a space pill opens
// Mission Control filtered to that workspace; clicking an agent's indicator focuses its
// terminal and highlights its top card. Both travel through shared("steer.nav").

import { View, div, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import {
  agents,
  checking,
  focused,
  layout,
  layoutOptions,
  props,
  run,
  setAgentOrder,
  setShared,
  settings,
  shared,
  spaces,
  theme,
} from "herdr";
import {
  BADGE_KEY,
  NAV_KEY,
  agentBadgeView,
  isCollapsedWidth,
  makeNav,
  ownerKeyForSpace,
  readSteerBadge,
  resolveModProps,
  sidebarToggleCommands,
  sidebarWidth,
  spaceBadgeView,
  stageSelectCommands,
} from "./steer_bus.js";

export const SECTIONS = Object.freeze(["top", "spaces", "agents"]);
export const RAIL_MARK_PX = 28;
const STATUS_RANK = Object.freeze({ blocked: 0, done: 1, working: 2, idle: 3 });
const HELPER_FOLD_KEY = "steer-side:helpers-flipped";

function safe(fn, fallback) {
  try {
    const v = fn();
    return v === undefined || v === null ? fallback : v;
  } catch {
    return fallback;
  }
}

function runAll(cmds) {
  for (const [cmd, args] of Array.isArray(cmds) ? cmds : []) run(cmd, args || {});
}

function stop(_e, cx) {
  if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
}

/** Theme color for an agent / space status. */
export function statusColor(t, status) {
  if (status === "blocked") return t.blocked;
  if (status === "done") return t.done;
  if (status === "working") return t.working;
  return t.idle || t.dim || t.muted;
}

/** Badge pill color: urgent red, action cobalt, neutral count. */
export function badgeColor(t, dark, tone) {
  if (tone === "urgent") return t.blocked || t.ansi1 || t.accent;
  if (tone === "action") return dark ? (t.ansi12 || t.ansi4 || t.accent) : (t.ansi4 || t.accent);
  return t.muted;
}

/** Stable space mark color from the theme's ansi palette (never a hardcoded hex). */
export function markColor(t, key) {
  const palette = [t.ansi4, t.ansi2, t.ansi5, t.ansi3, t.ansi6, t.ansi1].filter(Boolean);
  if (!palette.length) return t.accent;
  let h = 0;
  for (const ch of String(key || "")) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return palette[h % palette.length];
}

/** First letter or leading emoji of a space name, for the lettered square mark. */
export function markGlyph(name) {
  const s = String(name || "").trim();
  if (!s) return "·";
  const first = Array.from(s)[0];
  return /[a-z]/i.test(first) ? first.toUpperCase() : first;
}

/** Agents in navigation order: pinned first, then blocked > done > working > idle, then name. */
export function orderAgents(list) {
  const rank = (a) => (Object.prototype.hasOwnProperty.call(STATUS_RANK, a?.status) ? STATUS_RANK[a.status] : 4);
  return (Array.isArray(list) ? list : [])
    .filter((a) => a && a.address)
    .map((a, idx) => ({ a, idx }))
    .sort((x, y) => (Number(Boolean(y.a.pinned)) - Number(Boolean(x.a.pinned))) || (rank(x.a) - rank(y.a)) || (x.idx - y.idx))
    .map((x) => x.a);
}

// Provider marks ship with the steer mod (mods/steer/icons, byte-identical to shared/icons).
export const AGENT_ICONS = Object.freeze(["provider-claude", "provider-codex", "provider-agy", "provider-jev", "terminal"]);

/** Steer icon kit path for a mark name (only names in AGENT_ICONS / "chevron-right"). */
export function sideIconPath(name) {
  return `mods/steer/icons/${name}.svg`;
}

/** Provider mark for an agent from its program / app name; any other program is "terminal". */
export function agentIconName(a) {
  const hay = [a?.program?.name, a?.program?.id, a?.app, a?.agent]
    .filter((x) => typeof x === "string")
    .join(" ")
    .toLowerCase();
  if (/\bclaude\b/.test(hay)) return "provider-claude";
  if (/\bcodex\b/.test(hay)) return "provider-codex";
  if (/\b(antigravity|agy)\b/.test(hay)) return "provider-agy";
  if (/\bjev\b/.test(hay)) return "provider-jev";
  return "terminal";
}

function agentIcon(a, size, color) {
  return svg(sideIconPath(agentIconName(a))).size(size).text_color(color).flex_none();
}

export function agentLabel(a) {
  return String(a?.tab_name || a?.title || a?.name || a?.program?.name || a?.app || "Agent");
}

function readHelperFlips() {
  try {
    if (typeof localStorage === "undefined") return [];
    const v = JSON.parse(localStorage.getItem(HELPER_FOLD_KEY) || "[]");
    return Array.isArray(v) ? v.map(String).slice(0, 200) : [];
  } catch {
    return [];
  }
}

function writeHelperFlips(list) {
  try {
    if (typeof localStorage !== "undefined") localStorage.setItem(HELPER_FOLD_KEY, JSON.stringify(list.slice(0, 200)));
  } catch {
    // Convenience only.
  }
}

export default class SteerSide extends View {
  init(p, _cx) {
    // Real Herdr GPUI passes undefined here: the layout block's props come from props().
    const opts = resolveModProps(p, props);
    const section = String(opts.section || "spaces");
    this.section = SECTIONS.includes(section) ? section : "spaces";
    this.width = 0;
    this.lastOrderSig = "";
    // Agents whose helpers are folded opposite to Settings › Look › Helpers (kept across restarts).
    this.helperFlips = new Set(checking() ? [] : readHelperFlips());
  }

  /** Icon-only rail below 160px: the measured block width, else the layout's sidebar size. */
  collapsed() {
    if (this.width > 0) return isCollapsedWidth(this.width);
    return isCollapsedWidth(sidebarWidth(safe(() => layout(), null)));
  }

  workspaces() {
    // Optional props.workspaces ({id,label,aliases}) maps space names to Steer owners;
    // without it a space matches the owner whose slug equals its name.
    const ws = safe(() => props()?.workspaces, []);
    return Array.isArray(ws) ? ws : [];
  }

  badge() {
    return readSteerBadge(safe(() => shared(BADGE_KEY), null));
  }

  publishNav(fields) {
    const nav = makeNav(safe(() => shared(NAV_KEY), null), fields, Date.now());
    if (!nav) return null;
    try {
      setShared(NAV_KEY, nav);
    } catch {
      return null;
    }
    return nav;
  }

  /** Space pill click: Mission Control filtered to that workspace. */
  openWorkspace(owner) {
    const nav = this.publishNav({ action: "open_workspace", owner, target: "mission" });
    if (nav) runAll(stageSelectCommands(safe(() => layout(), null), "triage"));
    return nav;
  }

  /** Agent indicator click: focus that agent's terminal and highlight its top card. */
  focusAgentCard(agent, view) {
    run("agent.focus", { terminal: agent.address });
    if (view?.topCode) {
      const nav = this.publishNav({ action: "open_card", code: view.topCode, target: "mission" });
      if (nav) runAll(stageSelectCommands(safe(() => layout(), null), "triage"));
    }
  }

  toggleHelpers(address) {
    if (this.helperFlips.has(address)) this.helperFlips.delete(address);
    else this.helperFlips.add(address);
    writeHelperFlips([...this.helperFlips]);
  }

  renderBadge(t, view, id, onClick) {
    const color = badgeColor(t, Boolean(safe(() => settings().dark, true)), view.tone);
    if (view.mode === "dot") {
      // Collapsed rail: compact corner badge overlaid on the mark (absolute, never clipped text).
      const tiny = view.count > 1;
      return div()
        .id(id)
        .absolute()
        .top(-3)
        .right(-3)
        .min_w(tiny ? 14 : 9)
        .h(tiny ? 14 : 9)
        .px(tiny ? 3 : 0)
        .rounded(99)
        .bg(color)
        .border_1()
        .border_color(t.chrome)
        .flex()
        .items_center()
        .justify_center()
        .cursor_pointer()
        .on_mouse_down("left", stop)
        .on_click((e, cx) => {
          stop(e, cx);
          onClick();
        })
        .when(tiny, (el) => el.child(div().text_size(8.5).font_bold().text_color(t.solid_foreground || t.background).child(view.label)));
    }
    return h_flex()
      .id(id)
      .h(18)
      .min_w(20)
      .px(6)
      .items_center()
      .justify_center()
      .rounded(99)
      .flex_none()
      .bg(view.tone === "neutral" ? t.raised : color)
      .cursor_pointer()
      .on_mouse_down("left", stop)
      .on_click((e, cx) => {
        stop(e, cx);
        onClick();
      })
      .child(div().text_size(10.5).font_bold().text_color(view.tone === "neutral" ? t.foreground : (t.solid_foreground || t.background)).child(view.label));
  }

  renderMark(t, space, marks, active) {
    const color = markColor(t, space.id || space.name);
    if (marks === "letter") {
      return h_flex()
        .size(20)
        .items_center()
        .justify_center()
        .rounded(5)
        .flex_none()
        .bg(color)
        .child(div().text_size(11).font_bold().text_color(t.solid_foreground || t.background).child(markGlyph(space.name)));
    }
    return div().size(active ? 9 : 8).rounded(99).flex_none().bg(color);
  }

  renderTop(t, collapsed) {
    const fold = h_flex()
      .id("steer-side-fold")
      .size(26)
      .items_center()
      .justify_center()
      .rounded(6)
      .flex_none()
      .cursor_pointer()
      .hover((s) => s.bg(t.hover || t.raised))
      .on_mouse_down("left", stop)
      .on_click(() => {
        const mode = safe(() => layoutOptions(), {})?.sidebar_button === "hide" ? "hide" : "rail";
        runAll(sidebarToggleCommands(safe(() => layout(), null), mode));
      })
      .child(div().text_size(12).text_color(t.muted).child("«"));
    const badge = this.badge();
    const root = h_flex().id("steer-side-top").size_full().items_center().bg(t.chrome);
    if (collapsed) {
      // Folded 44px rail: a framed, high-contrast expand button above the space marks (never blank).
      const expand = h_flex()
        .id("steer-side-fold")
        .size(RAIL_MARK_PX)
        .items_center()
        .justify_center()
        .rounded(7)
        .flex_none()
        .bg(t.raised || t.surface)
        .border_1()
        .border_color(t.border)
        .cursor_pointer()
        .hover((s) => s.bg(t.hover || t.selected || t.raised))
        .on_mouse_down("left", stop)
        .on_click(() => {
          const mode = safe(() => layoutOptions(), {})?.sidebar_button === "hide" ? "hide" : "rail";
          runAll(sidebarToggleCommands(safe(() => layout(), null), mode));
        })
        .child(svg(sideIconPath("chevron-right")).size(15).text_color(t.foreground).flex_none());
      return root.justify_center().child(expand);
    }
    return root
      .px(10)
      .gap(8)
      .child(div().text_size(13).font_bold().text_color(t.foreground).child("Steer"))
      .child(div().text_size(10.5).text_color(badge.offline ? t.blocked : t.muted).child(badge.offline ? "offline" : badge.total ? `${badge.total} open` : "all clear"))
      .child(div().flex_1())
      .child(fold);
  }

  renderSpaces(t, collapsed) {
    const list = safe(() => spaces(), []);
    const focus = safe(() => focused(), null);
    const fid = typeof focus?.space === "object" && focus?.space ? focus.space.id : focus?.space;
    const marks = safe(() => layoutOptions(), {})?.space_marks === "letter" ? "letter" : "dot";
    const badge = this.badge();
    const ws = this.workspaces();
    const root = v_flex().id("steer-side-spaces").size_full().min_h(0).bg(t.chrome).py(6).gap(2).overflow_y_scrollbar();
    if (!collapsed) root.child(div().px(12).pb(4).text_size(10.5).font_semibold().text_color(t.muted).child("SPACES"));
    root.children(list.filter((sp) => sp && sp.id).map((sp) => {
      const active = sp.id === fid || Boolean(sp.active);
      const owner = ownerKeyForSpace(sp, ws);
      const view = spaceBadgeView(badge, owner, { collapsed });
      const status = String(sp.status || "idle");
      if (collapsed) {
        return h_flex()
          .id(`steer-space-${sp.id}`)
          .w_full()
          .h(36)
          .items_center()
          .justify_center()
          .cursor_pointer()
          .on_click(() => run("space.select", { id: sp.id }))
          .child(
            div()
              .id(`steer-space-mark-${sp.id}`)
              .relative()
              .size(RAIL_MARK_PX)
              .rounded(7)
              .flex()
              .items_center()
              .justify_center()
              .bg(active ? t.selected || t.raised : t.chrome)
              .border_1()
              .border_color(status === "blocked" ? t.blocked : (active ? t.border : t.chrome))
              .hover((s) => s.bg(t.hover || t.raised))
              .child(this.renderMark(t, sp, "letter", active))
              .when(Boolean(view), (el) => el.child(this.renderBadge(t, view, `steer-space-badge-${sp.id}`, () => this.openWorkspace(view.owner)))),
          );
      }
      return h_flex()
        .id(`steer-space-${sp.id}`)
        .mx(6)
        .h(30)
        .px(8)
        .gap(8)
        .items_center()
        .rounded(7)
        .bg(active ? (t.selected || t.raised) : t.chrome)
        .cursor_pointer()
        .hover((s) => s.bg(active ? (t.selected || t.raised) : (t.hover || t.raised)))
        .on_click(() => run("space.select", { id: sp.id }))
        .child(this.renderMark(t, sp, marks, active))
        .child(div().flex_1().min_w(0).text_size(12.5).font_semibold().text_color(active ? t.foreground : t.muted).truncate().child(String(sp.name || "space")))
        .when(status !== "idle", (el) => el.child(div().size(6).rounded(99).flex_none().bg(statusColor(t, status))))
        .when(Boolean(view), (el) => el.child(this.renderBadge(t, view, `steer-space-badge-${sp.id}`, () => this.openWorkspace(view.owner))));
    }));
    return root;
  }

  renderAgentRow(t, a, collapsed, badge, { helperCount = 0, nested = false } = {}) {
    const view = agentBadgeView(badge, a, { collapsed });
    const color = statusColor(t, a.status);
    if (collapsed) {
      return h_flex()
        .id(`steer-agent-${a.address}`)
        .w_full()
        .h(34)
        .items_center()
        .justify_center()
        .cursor_pointer()
        .on_click(() => run("agent.focus", { terminal: a.address }))
        .child(
          div()
            .id(`steer-agent-mark-${a.address}`)
            .relative()
            .size(RAIL_MARK_PX)
            .rounded(99)
            .flex()
            .items_center()
            .justify_center()
            .bg(a.focused ? (t.selected || t.raised) : t.chrome)
            .border_1()
            .border_color(color)
            .hover((s) => s.bg(t.hover || t.raised))
            .child(agentIcon(a, 15, a.status === "idle" || !a.status ? t.foreground : color))
            .when(Boolean(view), (el) => el.child(this.renderBadge(t, view, `steer-agent-badge-${a.address}`, () => this.focusAgentCard(a, view)))),
        );
    }
    const space = safe(() => spaces(), []).find((s) => s && s.id === a.space);
    return h_flex()
      .id(`steer-agent-${a.address}`)
      .mx(6)
      .ml(nested ? 22 : 6)
      .h(30)
      .px(8)
      .gap(8)
      .items_center()
      .rounded(7)
      .bg(a.focused ? (t.selected || t.raised) : t.chrome)
      .cursor_pointer()
      .hover((s) => s.bg(t.hover || t.raised))
      .on_click(() => run("agent.focus", { terminal: a.address }))
      .child(agentIcon(a, 14, color))
      .child(
        v_flex()
          .flex_1()
          .min_w(0)
          .child(div().text_size(12).font_semibold().text_color(t.foreground).truncate().child(agentLabel(a)))
          .when(Boolean(space?.name), (el) => el.child(div().text_size(10).text_color(t.dim || t.muted).truncate().child(String(space.name)))),
      )
      .when(helperCount > 0, (el) => el.child(
        div()
          .id(`steer-agent-helpers-${a.address}`)
          .px(5)
          .rounded(4)
          .text_size(10)
          .text_color(t.muted)
          .hover((s) => s.bg(t.raised))
          .on_mouse_down("left", stop)
          .on_click((e, cx) => {
            stop(e, cx);
            this.toggleHelpers(a.address);
            cx.notify();
          })
          .child(`+${helperCount}`),
      ))
      .when(Boolean(view), (el) => el.child(this.renderBadge(t, view, `steer-agent-badge-${a.address}`, () => this.focusAgentCard(a, view))));
  }

  renderAgents(t, collapsed) {
    const all = orderAgents(safe(() => agents(), []));
    const order = all.map((a) => a.address);
    const sig = order.join(",");
    if (sig !== this.lastOrderSig) {
      // Herdr: a mod displaying agents publishes their navigation order on render.
      this.lastOrderSig = sig;
      try {
        setAgentOrder(order);
      } catch {
        // Older builds without setAgentOrder.
      }
    }
    const badge = this.badge();
    const helpersShown = safe(() => layoutOptions(), {})?.helpers !== "folded";
    const byParent = new Map();
    const tops = [];
    const addresses = new Set(order);
    for (const a of all) {
      if (a.parent && addresses.has(a.parent)) {
        if (!byParent.has(a.parent)) byParent.set(a.parent, []);
        byParent.get(a.parent).push(a);
      } else {
        tops.push(a);
      }
    }
    const root = v_flex().id("steer-side-agents").size_full().min_h(0).bg(t.chrome).py(6).gap(2).overflow_y_scrollbar();
    if (!collapsed) root.child(div().px(12).pb(4).text_size(10.5).font_semibold().text_color(t.muted).child(`AGENTS · ${all.length}`));
    for (const a of tops) {
      const helpers = byParent.get(a.address) || [];
      const open = helpersShown !== this.helperFlips.has(a.address);
      // A helper that needs you always shows, even when its parent's helpers are folded.
      const shown = open ? helpers : helpers.filter((h) => h.status === "blocked");
      root.child(this.renderAgentRow(t, a, collapsed, badge, { helperCount: collapsed ? 0 : helpers.length - shown.length }));
      for (const h of shown) root.child(this.renderAgentRow(t, h, collapsed, badge, { nested: true }));
    }
    return root;
  }

  render(_cx) {
    const t = theme();
    const collapsed = this.collapsed();
    let body;
    if (this.section === "top") body = this.renderTop(t, collapsed);
    else if (this.section === "agents") body = this.renderAgents(t, collapsed);
    else body = this.renderSpaces(t, collapsed);
    return v_flex()
      .id("root")
      .size_full()
      .min_h(0)
      .bg(t.chrome)
      .text_color(t.foreground)
      .on_size_change((size, cx) => {
        // on_size_change reports window px; layout px = window px / zoom.
        const rawZ = Number(safe(() => settings().zoom, 1));
        const zoom = Number.isFinite(rawZ) && rawZ > 0 ? rawZ : 1;
        const w = Math.round((Number(size?.width) || 0) / zoom);
        if (w !== this.width) {
          this.width = w;
          cx.notify();
        }
      })
      .child(body);
  }
}
