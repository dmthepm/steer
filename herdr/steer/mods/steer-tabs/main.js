// Steer top bar for the Steer layout (46px `tabs` block, window_drag).
//
//   Left:  sidebar button (Settings › Look › Sidebar button = hide, or a hidden sidebar),
//          the shown space's tabs (status dot, close ×) and the + menu.
//   Right: Terminals | Steer · N mode toggle (red/amber dot on urgent cards or warn/crit system),
//          + Dump (Quick Dump dialog), and the Files | Changes | Deck · N panel strip, which
//          remembers the panel choice per space; window buttons where the system draws none.
//
// Reads only the non-secret shared("steer.badge") and writes only shared("steer.nav")
// (allowlisted action + view). Every layout change is a planned [command, args] list from
// steer_bus.js, run from click/command handlers, never from render().

import { View, div, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import {
  checking,
  closeOverlay,
  focused,
  knownAgents,
  layout,
  layoutOptions,
  nextCommand,
  openOverlay,
  props as herdrProps,
  run,
  setShared,
  settings,
  shared,
  spaces,
  theme,
  window as appWindow,
} from "herdr";
import {
  BADGE_KEY,
  NAV_KEY,
  findLayoutNode,
  isCollapsedWidth,
  makeNav,
  modeToggleView,
  nodeHidden,
  panelMemoryKey,
  panelRestoreCommands,
  panelSelection,
  panelStripView,
  panelToggleCommands,
  readSteerBadge,
  resolveModProps,
  sanitizePanelChoice,
  sidebarToggleCommands,
  sidebarWidth,
  stackActive,
  stageSelectCommands,
  stageToggleCommands,
} from "./steer_bus.js";
import { typeScale } from "./type_scale.js";

export const BAR_HEIGHT = 46;
export const DUMP_DIALOG = Object.freeze({ mod: "steer", kind: "dialog", width: 560, height: 280, props: Object.freeze({ role: "dump" }) });
const HEX_RE = /^#[0-9a-f]{6}$/i;

/** Crisp 16×16 currentColor icon shipped with this mod (replaces text glyphs like ☰ and +). */
function icon(name, size, color) {
  return svg(`mods/steer-tabs/icons/${name}.svg`).size(size).text_color(color).flex_none();
}

function tint(color, alpha) {
  const s = String(color || "");
  return HEX_RE.test(s) ? `${s}${alpha}` : s;
}

function safe(fn, fallback) {
  try {
    const v = fn();
    return v === undefined ? fallback : v;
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

/** The shown space: focused().space (an id or an object), else the active one, else the first. */
export function currentSpace(spaceList, focus) {
  const list = Array.isArray(spaceList) ? spaceList : [];
  const fs = focus?.space;
  const fid = typeof fs === "object" && fs ? fs.id : fs;
  return list.find((s) => s && s.id === fid) || list.find((s) => s && (s.active || s.shown)) || list[0] || null;
}

/** Visible tabs of a space with their display name and active flag. */
export function tabRows(space, focus) {
  const tabs = Array.isArray(space?.tabs) ? space.tabs : [];
  const ft = focus?.tab;
  const fid = typeof ft === "object" && ft ? ft.id : ft;
  return tabs
    .filter((tb) => tb && !tb.settled)
    .map((tb, idx) => ({
      id: String(tb.id ?? ""),
      label: String(tb.name || tb.index || idx + 1),
      status: String(tb.status || "idle"),
      active: fid ? tb.id === fid : Boolean(tb.active || tb.selected || tb.shown),
    }));
}

/** Remembered panel choice for a space: null when nothing was remembered yet. */
export function readPanelMemory(spaceId) {
  const key = panelMemoryKey(spaceId);
  if (!key) return null;
  try {
    if (typeof localStorage === "undefined") return null;
    const raw = localStorage.getItem(key);
    return raw === null ? null : sanitizePanelChoice(raw);
  } catch {
    return null;
  }
}

export function writePanelMemory(spaceId, choice) {
  const key = panelMemoryKey(spaceId);
  if (!key) return;
  try {
    if (typeof localStorage !== "undefined") localStorage.setItem(key, sanitizePanelChoice(choice));
  } catch {
    // Convenience only.
  }
}

/** Below this window width (layout px), entering Mission Control folds the sidebar to its rail. */
export const MISSION_FOLD_BELOW_PX = 1366;
export const SIDEBAR_RAIL_PX = 44;

/** Herdr window width in layout px (window px ÷ zoom); 0 when the host doesn't report one. */
export function logicalWindowWidth(win, s) {
  const raw = Number(win?.width);
  if (!Number.isFinite(raw) || raw <= 0) return 0;
  const z = Number(s?.zoom);
  return Math.round(raw / (Number.isFinite(z) && z > 0 ? z : 1));
}

/**
 * Entering Mission Control on a laptop-sized window (< 1366 layout px) with the terminal peek
 * showing: fold the expanded sidebar to its 44px rail, so a 1280px window gives Mission ~730px
 * (2-pane) instead of ~596px. Returns { cmds, fromPx }; fromPx is restored on the way back.
 */
export function missionSidebarFold(tree, { windowPx = 0, peekOption = "on" } = {}) {
  const none = { cmds: [], fromPx: 0 };
  if (!findLayoutNode(tree, "sidebar") || nodeHidden(tree, "sidebar")) return none;
  const fromPx = sidebarWidth(tree);
  if (!fromPx || isCollapsedWidth(fromPx)) return none;
  if (!(windowPx > 0 && windowPx < MISSION_FOLD_BELOW_PX)) return none;
  if (peekOption === "off" || !findLayoutNode(tree, "triage-agent") || nodeHidden(tree, "triage-agent")) return none;
  return { cmds: [["layout.resize", { id: "sidebar", px: SIDEBAR_RAIL_PX }]], fromPx };
}

/** Leaving Mission Control: re-expand a sidebar Steer folded, unless the operator resized it since. */
export function missionSidebarRestore(tree, fromPx) {
  const px = Number(fromPx);
  if (!Number.isFinite(px) || px <= 0) return [];
  if (!findLayoutNode(tree, "sidebar") || nodeHidden(tree, "sidebar")) return [];
  if (sidebarWidth(tree) !== SIDEBAR_RAIL_PX) return [];
  return [["layout.resize", { id: "sidebar", px }]];
}

/** Publish an allowlisted nav signal for the Steer views (never a URL, never card text). */
export function publishNav(fields, now = Date.now()) {
  const nav = makeNav(safe(() => shared(NAV_KEY), null), fields, now);
  if (!nav) return null;
  try {
    setShared(NAV_KEY, nav);
  } catch {
    return null;
  }
  return nav;
}

export default class SteerTabs extends View {
  init(p, cx) {
    // Real Herdr GPUI passes undefined here: layout / overlay props come from herdr's props().
    const opts = resolveModProps(p, herdrProps);
    this.role = opts.role === "new-menu" ? "new-menu" : "bar";
    this.overlayId = opts.overlay ?? null;
    this.menuSpace = typeof opts.space === "string" ? opts.space : null;
    this.closed = false;
    this.lastSpaceId = null;
    this.panelSyncScheduled = false;
    this.lastStage = null;
    this.stageSyncScheduled = false;
    this.foldedFromPx = 0;
    this.knownAgents = [];
    if (checking()) return;
    if (this.role === "new-menu") {
      cx.spawn(async (cx) => {
        try {
          const list = await knownAgents({});
          if (this.closed) return;
          this.knownAgents = (Array.isArray(list) ? list : []).filter((a) => a && a.installed && Array.isArray(a.run)).slice(0, 8);
          cx.notify();
        } catch {
          // The plain New tab / New space entries still work.
        }
      });
      return;
    }
    cx.spawn(async (cx) => {
      while (!this.closed) {
        const cmd = await nextCommand();
        if (this.closed) break;
        this.handleCommand(typeof cmd === "string" ? cmd : String(cmd?.name || ""));
        cx.notify();
      }
    });
  }

  async close(_cx) {
    this.closed = true;
  }

  tree() {
    return safe(() => layout(), null);
  }

  /** Global keys (keys.json) land here: this bar is always on screen in the Steer layout. */
  terminalFocusOpts() {
    const focus = safe(() => focused(), null);
    let fallbackTerminal = "";
    try {
      if (typeof localStorage !== "undefined") {
        const raw = localStorage.getItem("steer:pinned-terminal");
        const parsed = raw ? JSON.parse(raw) : null;
        if (parsed && typeof parsed.terminal === "string") fallbackTerminal = parsed.terminal.trim();
      }
    } catch {
      // Ignore storage read failures.
    }
    return { focus, fallbackTerminal };
  }

  handleCommand(name) {
    const tree = this.tree();
    if (name === "toggle_mode") runAll(this.withSidebarFit(tree, stageToggleCommands(tree, this.terminalFocusOpts())));
    else if (name === "open_dump") this.openDump();
    else if (name === "toggle_drawer") this.togglePanel("steer-drawer");
    else if (name === "open_actions") {
      publishNav({ action: "open_view", view: "actions", target: "mission" });
      runAll(this.withSidebarFit(tree, stageSelectCommands(tree, "triage")));
    } else if (name === "open_system") {
      // "system" is the smart-segment alias: Mission lands on whichever of Live | Playbooks is alerting.
      publishNav({ action: "open_view", view: "system", target: "mission" });
      runAll(this.withSidebarFit(tree, stageSelectCommands(tree, "triage")));
    } else if (name === "toggle_sidebar") this.toggleSidebar();
    else return false;
    return true;
  }

  openDump() {
    try {
      return openOverlay({ ...DUMP_DIALOG, props: { ...DUMP_DIALOG.props } });
    } catch {
      return null;
    }
  }

  setMode(child) {
    const tree = this.tree();
    runAll(this.withSidebarFit(tree, stageSelectCommands(tree, child, this.terminalFocusOpts())));
  }

  /** Sidebar fold (entering Mission) or restore (leaving it) for a stage switch to `stage`. */
  sidebarFitCommands(tree, stage) {
    if (stage === "triage") {
      const plan = missionSidebarFold(tree, {
        windowPx: logicalWindowWidth(safe(() => appWindow(), null), safe(() => settings(), null)),
        peekOption: (safe(() => layoutOptions(), {}) || {}).triage_terminal_peek,
      });
      if (plan.cmds.length) this.foldedFromPx = plan.fromPx;
      return plan.cmds;
    }
    const cmds = missionSidebarRestore(tree, this.foldedFromPx);
    this.foldedFromPx = 0;
    return cmds;
  }

  /** Prefix a stage switch with its sidebar fit, so Mission lays out once at its final width. */
  withSidebarFit(tree, cmds) {
    const sel = cmds.find((c) => c[0] === "layout.select" && c[1]?.stack === "stage");
    const target = sel ? sel[1].child : null;
    if (!target || target === stackActive(tree, "stage")) return cmds;
    this.lastStage = target;
    return [...this.sidebarFitCommands(tree, target), ...cmds];
  }

  /** Render-time: a stage switch from elsewhere (a card link, Coding Mode) schedules the same fit. */
  noteStage(tree, cx) {
    const stage = stackActive(tree, "stage");
    if (stage === this.lastStage) return;
    const first = this.lastStage === null;
    this.lastStage = stage;
    if (first || this.stageSyncScheduled) return;
    this.stageSyncScheduled = true;
    cx.timer.after(1, () => {
      this.stageSyncScheduled = false;
      if (this.closed) return;
      const now = this.tree();
      runAll(this.sidebarFitCommands(now, stackActive(now, "stage")));
    });
  }

  togglePanel(child) {
    const tree = this.tree();
    const cmds = panelToggleCommands(tree, child, this.terminalFocusOpts());
    runAll(cmds);
    const space = currentSpace(safe(() => spaces(), []), safe(() => focused(), null));
    if (space && cmds.length) {
      const hiding = cmds.length === 1 && cmds[0][0] === "layout.hide";
      writePanelMemory(space.id, hiding ? "" : child);
    }
  }

  toggleSidebar() {
    const mode = safe(() => layoutOptions(), {})?.sidebar_button === "hide" ? "hide" : "rail";
    runAll(sidebarToggleCommands(this.tree(), mode));
  }

  /** Render-time: when the shown space changed, schedule (never run) its panel restore. */
  noteSpace(space, cx) {
    const id = space ? String(space.id) : null;
    if (id === this.lastSpaceId) return;
    const first = this.lastSpaceId === null;
    this.lastSpaceId = id;
    if (first || !id || this.panelSyncScheduled) return;
    this.panelSyncScheduled = true;
    cx.timer.after(1, () => {
      this.panelSyncScheduled = false;
      if (this.closed) return;
      const choice = readPanelMemory(id);
      if (choice !== null) runAll(panelRestoreCommands(this.tree(), choice));
    });
  }

  renderTab(t, ts, row) {
    const statusColor = row.status === "blocked" ? t.blocked : row.status === "done" ? t.done : row.status === "working" ? t.working : null;
    return h_flex()
      .id(`steer-tab-${row.id}`)
      .h(28)
      .px(12)
      .gap(8)
      .items_center()
      .rounded(6)
      .flex_none()
      .bg(row.active ? t.background : t.chrome)
      .border_1()
      .border_color(row.active ? t.border : t.chrome)
      .cursor_pointer()
      .hover((s) => s.bg(row.active ? t.background : (t.hover || t.raised)))
      .on_mouse_down("left", stop)
      .on_click(() => run("tab.select", { id: row.id }))
      .when(Boolean(statusColor), (el) => el.child(div().size(6).rounded(999).bg(statusColor)))
      .child(div().text_size(ts.sub).font_semibold().text_color(row.active ? t.foreground : t.muted).child(row.label))
      .when(row.active, (el) => el.child(
        div()
          .id(`steer-tab-close-${row.id}`)
          .px(4)
          .rounded(4)
          .text_size(ts.pill)
          .text_color(t.dim || t.muted)
          .hover((s) => s.bg(t.raised))
          .on_click((e, cx) => {
            stop(e, cx);
            run("tab.close", { id: row.id });
          })
          .child("×"),
      ));
  }

  renderModeToggle(t, ts, badge, tree) {
    const m = modeToggleView(badge, stackActive(tree, "stage"));
    const dotColor = m.dot === "urgent" ? t.blocked : m.dot === "watch" ? (t.ansi11 || t.ansi3 || t.accent) : null;
    const seg = (id, child, label, withDot) => {
      const active = m.active === child;
      return h_flex()
        .id(id)
        .h(28)
        .px(12)
        .gap(8)
        .items_center()
        .rounded(6)
        .bg(active ? t.background : t.raised)
        .cursor_pointer()
        .on_mouse_down("left", stop)
        .on_click(() => this.setMode(child))
        .child(div().text_size(ts.sub).font_semibold().text_color(active ? t.foreground : t.muted).child(label))
        .when(withDot && Boolean(dotColor), (el) => el.child(div().id("steer-mode-dot").size(8).rounded(999).bg(dotColor)));
    };
    return h_flex()
      .id("steer-mode-toggle")
      .p(2)
      .gap(2)
      .rounded(8)
      .bg(t.raised)
      .flex_none()
      .child(seg("steer-mode-terminals", "terminals", "Terminals", false))
      .child(seg("steer-mode-steer", "triage", m.steerLabel, true));
  }

  renderPanelStrip(t, ts, badge, tree) {
    const items = panelStripView(badge, stackActive(tree, "stage") === "triage" ? "" : panelSelection(tree));
    return h_flex()
      .id("steer-panel-strip")
      .gap(2)
      .flex_none()
      .children(items.map((it) => h_flex()
        .id(`steer-panel-${it.child}`)
        .h(28)
        .px(8)
        .items_center()
        .rounded(6)
        .bg(it.active ? t.background : t.chrome)
        .border_1()
        .border_color(it.active ? t.border : t.chrome)
        .cursor_pointer()
        .hover((s) => s.bg(it.active ? t.background : (t.hover || t.raised)))
        .on_mouse_down("left", stop)
        .on_click(() => this.togglePanel(it.child))
        .child(div().text_size(ts.sub).font_semibold().text_color(it.active ? t.foreground : t.muted).child(it.label))));
  }

  renderWindowButtons(t, ts) {
    const w = safe(() => appWindow(), null);
    if (!w || w.buttons === true || w.platform === "macos") return null;
    const btn = (id, glyph, cmd) => h_flex()
      .id(id)
      .size(28)
      .items_center()
      .justify_center()
      .rounded(6)
      .cursor_pointer()
      .hover((s) => s.bg(cmd === "window.close" ? tint(t.blocked, "44") : (t.hover || t.raised)))
      .on_mouse_down("left", stop)
      .on_click(() => run(cmd, {}))
      .child(div().text_size(ts.sub).text_color(t.muted).child(glyph));
    return h_flex()
      .id("steer-window-buttons")
      .gap(2)
      .flex_none()
      .child(btn("steer-win-min", "–", "window.minimize"))
      .child(btn("steer-win-max", w.maximized ? "❐" : "□", "window.maximize"))
      .child(btn("steer-win-close", "×", "window.close"));
  }

  renderBar(cx) {
    const t = theme();
    const ts = typeScale();
    const tree = this.tree();
    const focus = safe(() => focused(), null);
    const space = currentSpace(safe(() => spaces(), []), focus);
    if (!checking()) {
      this.noteSpace(space, cx);
      this.noteStage(tree, cx);
    }
    const badge = readSteerBadge(safe(() => shared(BADGE_KEY), null));
    const opts = safe(() => layoutOptions(), {}) || {};
    const sidebarHidden = nodeHidden(tree, "sidebar");
    const showSidebarBtn = opts.sidebar_button === "hide" || sidebarHidden;
    const w = safe(() => appWindow(), null);
    const macPad = w?.platform === "macos" && (sidebarHidden || isCollapsedWidth(sidebarWidth(tree))) ? 76 : 0;

    const left = h_flex().id("steer-tabs-left").flex_1().min_w(0).gap(4).items_center().overflow_x_scroll();
    if (showSidebarBtn) {
      left.child(
        h_flex()
          .id("steer-sidebar-btn")
          .size(28)
          .items_center()
          .justify_center()
          .rounded(6)
          .flex_none()
          .cursor_pointer()
          .hover((s) => s.bg(t.hover || t.raised))
          .on_mouse_down("left", stop)
          .on_click(() => this.toggleSidebar())
          .child(icon("sidebar", 14, t.muted)),
      );
    }
    left.children(tabRows(space, focus).map((row) => this.renderTab(t, ts, row)));
    left.child(
      h_flex()
        .id("steer-tab-new")
        .size(28)
        .items_center()
        .justify_center()
        .rounded(6)
        .flex_none()
        .cursor_pointer()
        .hover((s) => s.bg(t.hover || t.raised))
        .on_mouse_down("left", stop)
        .on_click((e) => {
          try {
            openOverlay({ mod: "steer-tabs", kind: "popup", width: 240, height: 300, at: e?.position, props: { role: "new-menu", space: space ? String(space.id) : null } });
          } catch {
            run("tab.new", {});
          }
        })
        .child(icon("plus", 14, t.muted)),
    );

    const right = h_flex()
      .id("steer-tabs-right")
      .gap(8)
      .items_center()
      .flex_none()
      .child(this.renderModeToggle(t, ts, badge, tree))
      .child(
        h_flex()
          .id("steer-dump-btn")
          .h(28)
          .px(12)
          .gap(4)
          .items_center()
          .rounded(6)
          .bg(t.raised)
          .cursor_pointer()
          .hover((s) => s.bg(t.hover || t.raised))
          .on_mouse_down("left", stop)
          .on_click(() => this.openDump())
          .child(icon("plus", 12, t.foreground))
          .child(div().text_size(ts.sub).font_semibold().text_color(t.foreground).child("Dump")),
      )
      .child(div().w(1).h(16).bg(t.border))
      .child(this.renderPanelStrip(t, ts, badge, tree));
    const wb = this.renderWindowButtons(t, ts);
    if (wb) right.child(wb);

    return h_flex()
      .id("steer-tabs-root")
      .size_full()
      .h(BAR_HEIGHT)
      .pl(8 + macPad)
      .pr(8)
      .gap(12)
      .items_center()
      .bg(t.chrome)
      .text_color(t.foreground)
      .child(left)
      .child(right);
  }

  /** role "new-menu": the + popup (New tab, installed agents, New space). */
  renderMenu() {
    const t = theme();
    const ts = typeScale();
    const close = () => {
      if (this.overlayId !== null && this.overlayId !== undefined) {
        try {
          closeOverlay(this.overlayId);
        } catch {
          // Already closed.
        }
      }
    };
    const item = (id, label, fn) => h_flex()
      .id(id)
      .w_full()
      .h(28)
      .px(12)
      .items_center()
      .rounded(6)
      .cursor_pointer()
      .hover((s) => s.bg(t.hover || t.raised))
      .on_click(() => {
        close();
        fn();
      })
      .child(div().text_size(ts.sub).text_color(t.foreground).truncate().child(label));
    const space = this.menuSpace ? { space: this.menuSpace } : {};
    return v_flex()
      .id("steer-new-menu")
      .size_full()
      .p(8)
      .gap(2)
      .bg(t.popover || t.surface)
      .child(item("steer-new-tab", "New tab", () => run("tab.new", { ...space })))
      .children(this.knownAgents.map((a, idx) => item(`steer-new-agent-${idx}`, `New ${String(a.name || a.program?.name || "agent")}`, () => run("tab.new", { ...space, argv: a.run }))))
      .child(div().h(1).my(4).bg(t.border))
      .child(item("steer-new-space", "New space", () => run("space.new", {})));
  }

  render(cx) {
    if (this.role === "new-menu") return this.renderMenu();
    return this.renderBar(cx);
  }
}

