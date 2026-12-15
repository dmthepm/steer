// Steer top bar for the Steer layout (46px `tabs` block, window_drag): the ONE Steer nav row.
//
//   Left:  sidebar button (Settings › Look › Sidebar button = hide, or a hidden sidebar),
//          the shown space's tabs (status dot, close ×) and the + menu.
//   Right: the job bar `Terminals | Deck · N | Agents · N | Machine ●` (Terminals is Coding Mode;
//          every job opens Mission Control on that view; the Deck drawer, when docked beside the
//          terminals, underlines its job while Terminals stays filled), + Dump (Quick Dump dialog),
//          the You button where the gear was (Later · History · Settings; `You · N` while Later is
//          not empty) and window buttons where the system draws none. A density
//          ladder (L0..L4, steer_bus.js BAR_DENSITIES) keeps every job segment whole from 1024 to
//          2560px windows at 11-20px fonts. The bar has no Files | Changes buttons: the right panel
//          only hosts the docked drawer, so a Files or Changes panel left open is hidden.
//
// Reads only the non-secret shared("steer.badge") and writes only shared("steer.nav")
// (allowlisted action + view). Every layout change is a planned [command, args] list from
// steer_bus.js, run from click/command handlers, never from render().

import { View, div, svg } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import {
  agents,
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
  terminals,
  theme,
  window as appWindow,
} from "herdr";
import {
  BADGE_KEY,
  BAR_CLUSTER_GAP,
  BAR_DOT_PX,
  BAR_GROUP_GAP,
  BAR_ICON_PX,
  BAR_PAD,
  BAR_SEG_GAP,
  BAR_SEG_H,
  NAV_KEY,
  STEER_JOBS,
  TERMINALS_BLOCK_ID,
  drawerReturnCommands,
  findLayoutNode,
  isCollapsedWidth,
  jobBarView,
  jobForView,
  youButtonView,
  liveTerminalAddresses,
  makeNav,
  nodeHidden,
  pickBarDensity,
  panelMemoryKey,
  panelRestoreCommands,
  panelSelection,
  panelToggleCommands,
  readSteerBadge,
  resolveModProps,
  sanitizePanelChoice,
  sidebarToggleCommands,
  sidebarWidth,
  stageOf,
  stageSelectCommands,
  stageTargetOf,
  stageToggleCommands,
  strayPanelCommands,
  tabsBlockWidth,
} from "./steer_bus.js";
import { typeScale } from "./type_scale.js";

export const BAR_HEIGHT = 46;
export const DUMP_DIALOG = Object.freeze({ mod: "steer", kind: "dialog", width: 560, height: 360, props: Object.freeze({ role: "dump" }) });
/**
 * Job commands (palette / keys) → the job they open. `open_actions` lands on Deck with the Actions chip. The older
 * command names stay bound for existing keys and palette history: Activity → Agents, Live / Playbooks → Machine.
 */
export const JOB_COMMANDS = Object.freeze({
  open_deck: "deck",
  open_agents: "agents",
  open_machine: "machine",
  open_activity: "agents",
  open_live: "machine",
  open_playbooks: "machine",
});
const POPUP_ROLES = new Set(["new-menu"]);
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

/** No-wrap text where the GPUI build supports it (labels are budgeted, never wrapped). */
function nowrap(el) {
  return typeof el.whitespace_nowrap === "function" ? el.whitespace_nowrap() : el;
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
  if (peekOption === "off" || !findLayoutNode(tree, TERMINALS_BLOCK_ID) || nodeHidden(tree, TERMINALS_BLOCK_ID)) return none;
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

/** One Job Bar status mark: a square while calm, round only when something alerts (urgent / offline). */
function jobDot(id, color, round = false) {
  const el = div().id(id).size(BAR_DOT_PX).flex_none().bg(color);
  return round ? el.rounded(999) : el;
}

export default class SteerTabs extends View {
  init(p, cx) {
    // Real Herdr GPUI passes undefined here: layout / overlay props come from herdr's props().
    const opts = resolveModProps(p, herdrProps);
    this.role = POPUP_ROLES.has(opts.role) ? opts.role : "bar";
    this.overlayId = opts.overlay ?? null;
    this.menuSpace = typeof opts.space === "string" ? opts.space : null;
    this.closed = false;
    this.lastSpaceId = null;
    this.panelSyncScheduled = false;
    this.lastStage = null;
    this.stageSyncScheduled = false;
    this.foldedFromPx = 0;
    this.drawerReturning = false;
    this.knownAgents = [];
    // The job Mission shows (last pick, or the view Mission last published) and the drawer's job.
    this.job = "deck";
    this.dockJob = "";
    this.seenMissionView = "";
    this.seenDrawerView = "";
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
    // A pin saved before a reboot names a terminal that is gone: steer_bus skips it unless Herdr lists it live.
    return { focus, fallbackTerminal, live: liveTerminalAddresses(safe(() => agents(), null), safe(() => terminals(), null)) };
  }

  /** Settings › Look › Terminal peek ("on" | "off"): off keeps Deck to Mission alone. */
  peekOption() {
    return (safe(() => layoutOptions(), {}) || {}).triage_terminal_peek === "off" ? "off" : "on";
  }

  /** Options for a stage switch: refocus target plus the peek option. */
  stageOpts() {
    return { ...this.terminalFocusOpts(), peek: this.peekOption() };
  }

  handleCommand(name) {
    const tree = this.tree();
    if (name === "toggle_mode") {
      const leaving = stageOf(tree) === "triage";
      runAll(this.withSidebarFit(tree, stageToggleCommands(tree, this.stageOpts())));
      if (leaving) this.syncDockedJob(tree);
    } else if (name === "open_dump") this.openDump();
    else if (name === "toggle_drawer") this.togglePanel("steer-drawer");
    else if (name === "open_actions") {
      // Actions is a Deck filter now: Mission lands on Deck with the Actions chip pressed.
      this.job = "deck";
      publishNav({ action: "open_view", view: "actions", target: "mission" });
      runAll(this.withSidebarFit(tree, stageSelectCommands(tree, "triage", this.stageOpts())));
    } else if (name === "open_system") {
      // The old System key (ctrl-shift-y) opens Fleet, which always lands on Agents (no smart landing).
      this.pickJob("agents");
    } else if (name === "open_you") this.openYou();
    else if (name === "open_settings") this.openYou("settings");
    else if (Object.prototype.hasOwnProperty.call(JOB_COMMANDS, name)) this.pickJob(JOB_COMMANDS[name]);
    else if (name === "toggle_sidebar") this.toggleSidebar();
    else return false;
    return true;
  }

  /**
   * One job bar click. Terminals shows the terminal stage (the docked drawer, if any, follows the
   * last job); any other job opens Mission Control on it and tells the drawer to follow.
   */
  pickJob(id) {
    const tree = this.tree();
    if (id === "terminals") {
      this.setMode("terminals");
      this.syncDockedJob(tree);
      return;
    }
    const job = jobForView(id);
    if (!job) return;
    this.job = job;
    // No target: Mission and a docked drawer both follow the pick.
    publishNav({ action: "open_view", view: job });
    runAll(this.withSidebarFit(tree, stageSelectCommands(tree, "triage", this.stageOpts())));
  }

  /** The You button (where the gear was): Mission Control's You view, or one of its sections. */
  openYou(section = "") {
    const tree = this.tree();
    this.job = "you";
    publishNav({ action: "open_view", view: section ? `you:${section}` : "you", target: "mission" });
    runAll(this.withSidebarFit(tree, stageSelectCommands(tree, "triage", this.stageOpts())));
  }

  /** The drawer shows whichever job the bar last picked (handler only). */
  syncDockedJob(tree) {
    const returning = this.drawerReturning;
    this.drawerReturning = false;
    if (panelSelection(tree) !== "steer-drawer" && !this.drawerOpening && !returning) return;
    const job = STEER_JOBS.includes(this.job) ? this.job : "";
    if (job) publishNav({ action: "open_view", view: job, target: "drawer" });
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
    runAll(this.withSidebarFit(tree, stageSelectCommands(tree, child, this.stageOpts())));
  }

  /**
   * Sidebar fold (entering Mission) or restore (leaving it) for a stage switch to `stage`. Leaving
   * also brings back the drawer this space remembers docked: entering Deck hid it.
   */
  sidebarFitCommands(tree, stage) {
    if (stage === "triage") {
      const plan = missionSidebarFold(tree, {
        windowPx: logicalWindowWidth(safe(() => appWindow(), null), safe(() => settings(), null)),
        peekOption: this.peekOption(),
      });
      if (plan.cmds.length) this.foldedFromPx = plan.fromPx;
      return plan.cmds;
    }
    const cmds = missionSidebarRestore(tree, this.foldedFromPx);
    this.foldedFromPx = 0;
    const space = currentSpace(safe(() => spaces(), []), safe(() => focused(), null));
    const back = space ? drawerReturnCommands(tree, readPanelMemory(space.id)) : [];
    if (back.length) this.drawerReturning = true;
    return [...cmds, ...back];
  }

  /** Wrap a stage switch in its sidebar fit (first, so Mission lays out once at its final width). */
  withSidebarFit(tree, cmds) {
    const target = stageTargetOf(cmds);
    if (!target || target === stageOf(tree)) return cmds;
    this.lastStage = target;
    const fit = this.sidebarFitCommands(tree, target);
    // The drawer comes back after Mission hides; the sidebar fold still leads.
    const lead = fit.filter((c) => c[0] === "layout.resize");
    const tail = fit.filter((c) => c[0] !== "layout.resize");
    return [...lead, ...cmds, ...tail];
  }

  /** Render-time: a stage switch from elsewhere (a card link, Coding Mode) schedules the same fit. */
  noteStage(tree, cx) {
    const stage = stageOf(tree);
    if (stage === this.lastStage) return;
    const first = this.lastStage === null;
    this.lastStage = stage;
    if (first || this.stageSyncScheduled) return;
    this.stageSyncScheduled = true;
    cx.timer.after(1, () => {
      this.stageSyncScheduled = false;
      if (this.closed) return;
      const now = this.tree();
      const stageNow = stageOf(now);
      runAll(this.sidebarFitCommands(now, stageNow));
      if (stageNow === "terminals") this.syncDockedJob(now);
    });
  }

  togglePanel(child) {
    const tree = this.tree();
    const cmds = panelToggleCommands(tree, child, this.terminalFocusOpts());
    if (child === "steer-drawer" && cmds.some((c) => c[0] === "layout.select" && c[1]?.child === "steer-drawer")) {
      // The drawer is a placement with no chrome of its own: it opens on the bar's job.
      this.drawerOpening = true;
      this.syncDockedJob(tree);
      this.drawerOpening = false;
    }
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

  /**
   * Render-time: when the shown space changed, schedule (never run) its panel restore. On the
   * first render, only a Files or Changes panel left open by an older layout is scheduled to hide.
   */
  noteSpace(space, cx) {
    const id = space ? String(space.id) : null;
    if (id === this.lastSpaceId) return;
    const first = this.lastSpaceId === null;
    this.lastSpaceId = id;
    if (this.panelSyncScheduled) return;
    if (first || !id) {
      if (!strayPanelCommands(this.tree()).length) return;
      this.panelSyncScheduled = true;
      cx.timer.after(1, () => {
        this.panelSyncScheduled = false;
        if (!this.closed) runAll(strayPanelCommands(this.tree()));
      });
      return;
    }
    this.panelSyncScheduled = true;
    cx.timer.after(1, () => {
      this.panelSyncScheduled = false;
      if (this.closed) return;
      const now = this.tree();
      // In Deck the drawer stays put away: leaving Deck brings back the space's remembered drawer.
      const choice = stageOf(now) === "triage" ? null : readPanelMemory(id);
      runAll(choice !== null ? panelRestoreCommands(now, choice) : strayPanelCommands(now));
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
      .on_click((e) => {
        if (e?.click_count >= 2) {
          run("tab.rename", { id: row.id });
          return;
        }
        run("tab.select", { id: row.id });
      })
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

  /** Render-time bookkeeping: adopt the view Mission / the drawer last published (never acts). */
  noteViews(badge) {
    if (badge.viewRole === "mission" && badge.view !== this.seenMissionView) {
      this.seenMissionView = badge.view;
      this.job = badge.view;
    } else if (badge.viewRole === "drawer" && badge.view !== this.seenDrawerView) {
      this.seenDrawerView = badge.view;
      this.dockJob = badge.view;
    }
  }

  /** Job bar model for this render: segments plus the density that fits the bar. */
  jobBarPlan(badge, tree, ts, { windowButtons = false, leftPad = 0, sidebarButton = false } = {}) {
    const stage = stageOf(tree);
    const docked = stage !== "triage" && panelSelection(tree) === "steer-drawer";
    const segs = jobBarView(badge, { stage, job: this.job, docked, dockJob: this.dockJob || this.job });
    const you = youButtonView(badge, { stage, job: this.job });
    const winPx = logicalWindowWidth(safe(() => appWindow(), null), safe(() => settings(), null));
    const fit = pickBarDensity(segs, ts, tabsBlockWidth(tree, winPx), { windowButtons, leftPad, sidebarButton, you });
    return { segs, you, ...fit };
  }

  renderJobBar(t, ts, plan) {
    const d = plan.density;
    const amber = t.ansi3 || t.ansi11 || t.accent;
    const dotColor = (dot) => (dot === "urgent" ? t.blocked : dot === "watch" ? amber : null);
    const seg = (m) => {
      const fg = m.active ? t.foreground : t.muted;
      let el = h_flex()
        .id(`steer-job-${m.id}`)
        .h(BAR_SEG_H)
        .px(d.segPx)
        .gap(4)
        .items_center()
        .rounded(6)
        .flex_none()
        .bg(m.active ? t.background : t.raised)
        // 2px underline: the docked drawer's job (Terminals stays filled); invisible otherwise.
        .border_b(2)
        .border_color(m.underline ? t.foreground : (m.active ? t.background : t.raised))
        .cursor_pointer()
        .hover((s) => s.bg(m.active ? t.background : (t.hover || t.selected || t.raised)))
        .on_mouse_down("left", stop)
        .on_click(() => this.pickJob(m.id));
      // Every job keeps its word at every density (Terminals included).
      el = el.child(nowrap(div().text_size(ts.sub).font_semibold()).text_color(fg).child(m.label));
      const dc = dotColor(m.dot);
      if (m.offline && d.countText) {
        el = el.child(nowrap(div().id(`steer-job-${m.id}-offline`).text_size(ts.pill).font_semibold()).text_color(t.blocked).child("Offline"));
      } else if (m.offline) {
        el = el.child(div().id(`steer-job-${m.id}-offline`).size(BAR_DOT_PX).rounded(999).flex_none().bg(t.blocked));
      } else if (m.countLabel && d.countText) {
        el = el.child(nowrap(div().id(`steer-job-${m.id}-count`).text_size(ts.pill).font_bold()).text_color(fg).child(`· ${m.countLabel}`));
        if (dc) el = el.child(jobDot(`steer-job-${m.id}-dot`, dc, m.dot === "urgent"));
      } else if (m.countLabel || dc) {
        el = el.child(jobDot(`steer-job-${m.id}-dot`, dc || fg, m.dot === "urgent"));
      }
      return el;
    };
    const kids = [];
    for (const m of plan.segs) {
      kids.push(seg(m));
      if (m.id === "deck") {
        // Hairline after Deck: Agents · Machine are the PWA's Fleet grouping.
        kids.push(h_flex().id("steer-job-sep").w(BAR_GROUP_GAP - BAR_SEG_GAP).h(16).flex_none().justify_center().child(div().w(1).h(16).bg(t.border)));
      }
    }
    return h_flex()
      .id("steer-job-bar")
      .p(2)
      .gap(BAR_SEG_GAP)
      .items_center()
      .rounded(8)
      .bg(t.raised)
      .flex_none()
      .children(kids);
  }

  renderDumpButton(t, ts, plan) {
    const btn = h_flex()
      .id("steer-dump-btn")
      .h(BAR_ICON_PX)
      .items_center()
      .justify_center()
      .rounded(6)
      .flex_none()
      .bg(t.raised)
      .cursor_pointer()
      .hover((s) => s.bg(t.hover || t.raised))
      .on_mouse_down("left", stop)
      .on_click(() => this.openDump());
    if (plan.density.iconDump) return btn.w(BAR_ICON_PX).child(icon("plus", 14, t.foreground));
    return btn
      .px(12)
      .gap(4)
      .child(icon("plus", 12, t.foreground))
      .child(nowrap(div().text_size(ts.sub).font_semibold()).text_color(t.foreground).child("Dump"));
  }

  /** The You button, where the gear was: `You` (+ `· N` while Later is not empty), filled while You shows. */
  renderYou(t, ts, plan) {
    const you = plan.you;
    const d = plan.density;
    const fg = you.active ? t.foreground : t.muted;
    let el = h_flex()
      .id("steer-you-btn")
      .h(BAR_ICON_PX)
      .min_w(BAR_ICON_PX)
      .px(d.segPx)
      .gap(4)
      .items_center()
      .justify_center()
      .rounded(6)
      .flex_none()
      .bg(you.active ? t.background : t.chrome)
      .cursor_pointer()
      .hover((s) => s.bg(you.active ? t.background : (t.hover || t.raised)))
      .on_mouse_down("left", stop)
      .on_click(() => this.openYou())
      .child(nowrap(div().text_size(ts.sub).font_semibold()).text_color(fg).child(you.label));
    if (you.countLabel && d.countText) {
      el = el.child(nowrap(div().id("steer-you-count").text_size(ts.pill).font_bold()).text_color(fg).child(`· ${you.countLabel}`));
    } else if (you.countLabel) {
      el = el.child(jobDot("steer-you-dot", fg, true));
    }
    return el;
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

    const wb = this.renderWindowButtons(t, ts);
    this.noteViews(badge);
    const plan = this.jobBarPlan(badge, tree, ts, { windowButtons: Boolean(wb), leftPad: macPad, sidebarButton: showSidebarBtn });
    const right = h_flex()
      .id("steer-tabs-right")
      .gap(plan.density.gap)
      .items_center()
      .flex_none()
      .child(this.renderJobBar(t, ts, plan))
      .child(this.renderDumpButton(t, ts, plan))
      .child(div().w(1).h(16).bg(t.border))
      .child(this.renderYou(t, ts, plan));
    if (wb) right.child(wb);

    return h_flex()
      .id("steer-tabs-root")
      .size_full()
      .h(BAR_HEIGHT)
      .pl(BAR_PAD + macPad)
      .pr(BAR_PAD)
      .gap(BAR_CLUSTER_GAP)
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

