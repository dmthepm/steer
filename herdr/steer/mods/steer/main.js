// Steer — Native GPUI Decision Deck Mod for Herdr Desktop.
// Follows official Herdr protocols: checking() guard, window()?.visible polling pause/resume,
// 100% theme() tokens, zero module-scope side effects, never holds cx across callbacks.
//
// Roles (props.role): "drawer" (default deck view: the standalone right dock, whose header is one
// job row, or the Steer layout's chrome-less right panel that follows the top bar's job), "mission"
// (full-screen Mission Control in the Steer layout's triage stage), "dump" (Quick Dump dialog)
// and "lightbox" (full-resolution image dialog; never polls, never touches the Dock badge).
// Only the on-screen view polls (poller.js); cross-view signals are non-secret (steer_bus.js).
// Media previews (media.js) and attachments (attachments.js) are driven from handlers only.

import { View, div } from "gpui-kit";
import { h_flex, v_flex, InputState, ScrollHandle } from "gpui-base";
import { checking, closeOverlay, exec, focused, layout, layoutOptions, nextCommand, notify, openOverlay, props as herdrProps, run, setBadge, settings, shared, theme, window as appWindow } from "herdr";
import {
  DEFAULT_DEMO_URL,
  DEFAULT_POLL_MS,
  clearStoredToken,
  loadConfig,
  resolveToken,
  saveConfig,
  saveToken,
  validateServerUrl,
  validateTokenValue,
} from "./auth.js";
import { newActivityState, refreshActivity, renderActivityView } from "./activity.js";
import { createClient } from "./api.js";
import { AttachmentSet } from "./attachments.js";
import { publishBadge } from "./badge.js";
import { DOWNVOTE_NOTE_MAX, mergeBalanceDeck, pickBalanceCard, renderBalanceDeck } from "./balance.js";
import { renderCard, renderDetailView, renderSetupView, renderShelves } from "./cards.js";
import { DumpComposer, HELD_DRAFT_MSG, dumpContextFromProps, isSubmitChord, renderDumpView } from "./dump.js";
import { LightboxState, renderLightbox, runLightboxCommand } from "./lightbox.js";
import { publishNav } from "./link.js";
import { MediaCache, hasImageMedia, mediaOrigin, openLightboxAtThumb, openLightboxForItem, purgeOriginCache } from "./media.js";
import {
  HANDOFF_SLOW_MS,
  HANDOFF_TIMEOUT_MS,
  actionFocusItems,
  buildCardHandoffExec,
  ensurePinnedTerminal,
  handoffErrorText,
  handoffFailureReason,
  isCompactMissionWidth,
  isHandoffTimeout,
  isMissionView,
  missionJob,
  pinCurrentTerminal,
  readPeekMode,
  readPinnedTerminal,
  readSavedRailWidth,
  renderMissionBody,
  resolveHandoffTarget,
  setPeekMode,
  snapBackToPinned,
  sortItems,
  syncAgentPeek,
} from "./mission.js";
import { SteerPoller, stateSignature } from "./poller.js";
import {
  REVIEW_INTENTS, auditAllNeedsPrompt, needsYouModel, auditFixPrompt, cleanContextRef, intentMeta, intentUndoSummary, isSystemOwner, normalizeTileAction, scopeAlerts,
  seedReplyDraft, setupPrompt, storedCardCode, systemOwnerId, updateHistoryBoundary,
} from "./steer_core.js";
import {
  NAV_KEY,
  isSteerLayout,
  jobBarView,
  jobBarWidth,
  jobForView,
  navIsFor,
  panelToggleCommands,
  resolveModProps,
  sanitizeNav,
  stageSelectCommands,
  stageToggleCommands,
  terminalFocusCommand,
  youButtonView,
  youSectionForView,
} from "./steer_bus.js";
import { closePriorityEditor, hostAgeTick, loadSystem, newSystemState, renderSystemSegment, stuckDeliveryRows } from "./system.js";
import { closeRoutineInspector, findSystemRoutine, openRoutineInspector, undoPreset } from "./routines.js";
import { handleTriageKey, handleTriageNamed } from "./triage.js";
import { ModalLease, steerModalOpen } from "./modal.js";
import { UNDO_WINDOW_MS, decisionUndoLabel, makeUndoEntry, runUndo } from "./undo.js";
import {
  actionButton,
  chip,
  copyToClipboard,
  iconBtn,
  intentIconEl,
  isLiveAddress,
  liveAddresses,
  logicalPx,
  openExternalUrl,
  runCommands,
  semanticColors,
  tint,
  typeScale,
  workspaceLabel,
} from "./ui.js";

const COPY_FEEDBACK_MS = 1800;
const DUMP_DIALOG = { width: 560, height: 360 };
// With a context the dialog adds the "↳" line and one row of starter chips.
const DUMP_CONTEXT_DIALOG = { width: 560, height: 430 };
const ROLES = new Set(["dump", "mission", "lightbox"]);
/** What the drawer shows: one job (Deck · Agents · Machine) or You (Later · History; Settings is the setup view). */
const DRAWER_VIEWS = Object.freeze(["deck", "agents", "machine", "you"]);
/** Standalone dock's job row densities, richest first; the last resort scrolls rather than clips. */
const DOCK_DENSITIES = Object.freeze([
  Object.freeze({ segPx: 12, countText: true }),
  Object.freeze({ segPx: 8, countText: true }),
  Object.freeze({ segPx: 8, countText: false }),
  Object.freeze({ segPx: 6, countText: false }),
  Object.freeze({ segPx: 4, countText: false }),
]);
const DOCK_ICON_PX = 32;
const DOCK_PAD_PX = 8;
const DOCK_GAP_PX = 4;
/** Layout and app-level commands any shown Steer view accepts from keys.json / the palette. */
const APP_COMMANDS = new Set(["toggle_mode", "toggle_drawer", "open_actions", "open_system", "open_dump", "refresh", "focus"]);

function readLayout() {
  try {
    return layout();
  } catch {
    return null;
  }
}

/** Settings › Look › Terminal peek: "off" keeps Deck to Mission alone (see steer_bus stageSelectCommands). */
function peekOption() {
  try {
    return (layoutOptions() || {}).triage_terminal_peek === "off" ? "off" : "on";
  } catch {
    return "on";
  }
}

function readNav() {
  try {
    return sanitizeNav(shared(NAV_KEY));
  } catch {
    return sanitizeNav(null);
  }
}

/** Pure read of OS window focus/active flag when the Herdr build reports it, else null. */
function readWindowActive() {
  try {
    const w = appWindow();
    if (!w || typeof w !== "object") return null;
    if (typeof w.focused === "boolean") return w.focused;
    if (typeof w.active === "boolean") return w.active;
    return null;
  } catch {
    return null;
  }
}

function readLocalText(key) {
  try {
    if (typeof localStorage === "undefined") return "";
    return String(localStorage.getItem(key) || "");
  } catch {
    return "";
  }
}

function writeLocalText(key, val) {
  try {
    if (typeof localStorage === "undefined") return;
    if (val) localStorage.setItem(key, val);
    else localStorage.removeItem(key);
  } catch {
    // Ignore storage errors.
  }
}

export default class SteerMod extends View {
  init(p, cx) {
    // Real Herdr GPUI passes undefined here: layout / overlay props come from herdr's props().
    const opts = resolveModProps(p, herdrProps);
    this.role = ROLES.has(opts.role) ? opts.role : "drawer";
    // layouts/steer.json mounts the drawer `bare`: zero chrome; the steer-tabs job bar picks its job.
    this.bare = this.role === "drawer" && opts.bare === true;
    this.overlayId = opts.overlay ?? null;
    this.closed = false;
    this.loading = false;
    this.pollInFlight = false;
    this.pollMs = DEFAULT_POLL_MS;
    this.timerStarted = false;

    this.config = null;
    this.token = null;
    this.tokenSource = "none";

    this.items = [];
    this.parkedActions = [];
    this.waiting = [];
    this.snoozed = [];
    this.workspaces = [];
    this.balanceDeck = { rev: "", cards: [] };
    this.balanceCardId = "";
    this.dailyPulse = [];
    this.activeAlerts = [];
    this.catchupCooldowns = {};
    this.catchupBusy = null;
    this.sysLevel = "ok";
    this.lastBadgeSig = "";
    this.activeOwner = "all";
    this.selectedIdx = 0;
    this.lastSyncedAt = null;
    this.hasLoadedOnce = false;
    this.error = "";
    this.manualRefreshState = "idle";
    this.manualRefreshSeq = 0;
    this.recentStats = null;

    // Slice 2 + v0.4 parity: Mission Control (resizable rail), the two doors (Fleet: Agents · Machine; You), peek, nav.
    this.missionView = "deck";
    this.drawerTab = "deck";
    this.sortDir = this.role === "mission" ? "newest" : null;
    this.missionRailPx = readSavedRailWidth();
    this.missionWidth = 0;
    this.compactDrillOpen = false;
    this.railDrag = null;
    this.railSplitterLastDown = 0;
    this.activity = newActivityState();
    this.system = newSystemState();
    this.peekMode = readPeekMode();
    this.pinnedTerminal = readPinnedTerminal();
    this.peekTerminal = null;
    this.lastTriage = null;
    this.navSeq = 0;
    this.navScheduled = false;
    this.lastWindowActive = readWindowActive();
    this.windowRefocusScheduled = false;

    this.detailCode = null;
    this.detailOwner = ""; // the workspace Detail was opened for, when the row named one (a History row always does)
    this.detailItem = null;
    this.threadEarlierCode = null; // the open card whose Thread shows its earlier turns (see renderThreadTrail)
    this.replyOpenCode = null;
    this.snoozeOpenCode = null;
    this.busyCode = null;
    // Card code -> { toast, slow }: one entry per send in flight, whichever card is clicked next.
    this.handoffBusy = new Map();
    this.handoffSentKey = null;
    // 1-click setup / audit prompts (empty states, alerts): busy key, sent key (both "<kind>:<id>").
    this.promptBusyKeys = new Set();
    this.promptCopyKeys = new Set();
    this.promptSentKey = null;
    this.copiedKey = null;
    this.undoEntry = null;
    this.undoSeq = 0;
    this.refineBusy = false;
    this.hiddenWaiting = new Set();
    this.nudgePending = new Set();

    this.fixOpenCode = null;
    this.followUpCode = null;
    this.downvote = null;
    this.pulseOpen = false;

    this.shelves = { parked: true, waiting: false, snoozed: false };
    this.showSetup = false;
    this.savingSetup = false;
    this.setupError = "";

    this.focusHandle = cx.focus_handle();
    this.scrollHandle = ScrollHandle.new();

    // Slice 3: authenticated media cache, Lightbox, composer attachments (keyed by card code).
    this.media = new MediaCache();
    this.replyAttachments = Object.create(null);
    this.followUpAttachments = Object.create(null);
    this.stashedFollowUps = Object.create(null);
    if (this.role === "lightbox") {
      // Pure viewer: only validated local cache paths arrive in props. No poller, no network,
      // no badge. Esc / × close the overlay; Herdr hands focus back to the opener, which
      // refocuses its own handle on the "focus" command. The command listener only maps a
      // keys.json `mod:steer` "escape" (steer.back) to close and "focus" to focus.
      this.lightbox = new LightboxState(opts);
      this.lightboxScroll = ScrollHandle.new();
      this.focusHandle?.focus?.();
      if (checking()) return;
      this.modalLease = new ModalLease("lightbox");
      this.modalLease.start(this, cx);
      cx.spawn(async (cx) => {
        while (!this.closed) {
          const cmd = await nextCommand();
          if (this.closed) break;
          const name = typeof cmd === "string" ? cmd : String(cmd?.name || cmd?.command || "");
          if (name === "back") runLightboxCommand(this, "close", cx);
          else if (name === "focus") this.focusHandle?.focus?.();
        }
      });
      return;
    }
    this.replyInput = InputState.new({ value: "", placeholder: "Write a reply or steer note..." });
    this.fixInput = InputState.new({ value: "", placeholder: "What should change? (optional)" });
    this.followUpInput = InputState.new({ value: "", placeholder: "Add a follow-up for the agent..." });
    this.historyInput = InputState.new({ value: "", placeholder: "Search decisions, notes, replies" });
    // Tap anything: { context_kind, context_id, context_label, context_level, owner } props (strings,
    // validated against steer_core's registry) open the dialog with a "↳" context line and starters.
    this.dumpComposer = this.role === "dump" ? new DumpComposer(dumpContextFromProps(opts)) : null;
    // HS231: "Steer routine" opens Quick Dump with { owner, prefill } props (validated after config loads).
    if (this.dumpComposer && opts.prefill) this.dumpComposer.queuePrefill(opts.owner, opts.prefill);
    this.setupUrlInput = InputState.new({ value: "", placeholder: "https://steer.example.ts.net or http://127.0.0.1:8787" });
    this.setupTokenInput = InputState.new({ value: "", placeholder: "Paste bearer token (optional for --demo)" });

    // Official Herdr check guard: never run timers, exec, or network calls during `herdr-app check`.
    if (checking()) return;

    if (this.role === "mission" && this.peekMode === "pinned") {
      ensurePinnedTerminal(this, { persist: true });
    }

    // Every role gets a poller handle (Quick Dump uses it only to announce changes).
    this.poller = new SteerPoller(this);
    this.navSeq = readNav().seq;

    // Quick Dump opens ready to type, and holds the modal lease so the deck behind it ignores
    // the keys.json `steer.*` actions its keystrokes also trigger.
    if (this.role === "dump") {
      this.modalLease = new ModalLease("dump");
      this.modalLease.start(this, cx);
      this.dumpComposer?.text?.state?.focus?.();
    }

    // Listen for focus and palette commands (`steer.refresh`, `focus`).
    cx.spawn(async (cx) => {
      while (!this.closed) {
        const cmd = await nextCommand();
        if (this.closed) break;
        const name = typeof cmd === "string" ? cmd : String(cmd?.name || cmd?.command || "");
        if (APP_COMMANDS.has(name)) this.handleAppCommand(name, cx);
        else if (this.role !== "dump" && !steerModalOpen() && handleTriageNamed(this, name, cx)) cx.notify();
      }
    });

    this.bootstrap(cx);
  }

  async close(_cx) {
    this.closed = true;
    this.modalLease?.release();
    // Only the lease holder owns the Dock badge, and only when no sibling Steer copy stays on screen.
    const ownsBadge = Boolean(this.poller?.holdsLease()) && !this.poller?.siblingOnScreen();
    this.poller?.release();
    // Persist the Quick Dump draft from a handler, never from render().
    this.dumpComposer?.sync();
    this.media?.forget();
    for (const send of this.handoffBusy.values()) this.closeHandoffToast(send);
    if (this.role !== "dump" && this.role !== "lightbox" && ownsBadge) {
      // Quick Dump, Lightbox and secondary copies never wipe the live Dock badge.
      try {
        setBadge(null);
      } catch {
        // Ignore badge clear failures on shutdown.
      }
    }
    for (const input of [
      this.replyInput,
      this.fixInput,
      this.followUpInput,
      this.historyInput,
      this.setupUrlInput,
      this.setupTokenInput,
      this.dumpComposer?.text?.state,
      this.downvote?.noteInput,
      this.system?.priorityEdit?.input,
    ]) {
      input?.release?.();
    }
  }

  /** Hand the keyboard back from a text field to the deck so single-key triage works again. */
  restoreTriageFocus(input) {
    input?.blur?.();
    this.focusHandle?.focus?.();
  }

  bootstrap(cx) {
    cx.spawn(async (cx) => {
      const cfg = await loadConfig();
      if (this.closed) return;
      if (!cfg) {
        this.showSetup = true;
        cx.notify();
        return;
      }
      this.config = cfg;
      this.pollMs = cfg.poll_ms || DEFAULT_POLL_MS;
      this.setupUrlInput.set_value(cfg.url);

      const resolved = await resolveToken(cfg);
      if (this.closed) return;
      this.token = resolved.token;
      this.tokenSource = resolved.source;

      if (!this.token && !cfg.demo) {
        this.showSetup = true;
        this.setupError = "No bearer token found in OS keyring or token file. Paste a token or connect to local --demo.";
        cx.notify();
        return;
      }

      if (this.role === "dump") {
        // The dialog only needs workspaces for its quick-tag pills: one config read, no poller.
        try {
          const clientCfg = await this.client()?.getConfig();
          if (!this.closed && Array.isArray(clientCfg?.workspaces)) {
            this.workspaces = clientCfg.workspaces;
            if (!this.dumpComposer?.applyPendingPrefill(this.workspaces)) {
              this.dumpComposer?.ensureDefaultOwner(this.workspaces);
            }
          }
        } catch {
          // Pills are optional; auto-routing still works.
        }
        if (!this.closed) cx.notify();
        return;
      }

      // Initial load goes through the single poller: it claims the lease when this copy is on
      // screen and the window is visible, and otherwise defers to the copy that is.
      this.startPolling(cx);
      this.poller.tick(cx, { force: true });
    });
  }

  /** Start the single-poller timer (poller.js): only the on-screen Steer view polls. */
  startPolling(cx) {
    if (this.timerStarted || checking() || !this.poller) return;
    this.timerStarted = true;
    this.poller.start(cx);
  }

  loadSystem(cx, opts = {}) {
    return loadSystem(this, cx, opts);
  }

  /** HS622: the poller's clock ages the Live host reading even while an /api/system load is held. */
  hostAgeTick(cx) {
    return hostAgeTick(this, cx);
  }

  /** Focus options for handing keyboard control back to the active (or pinned) terminal. */
  terminalFocusOpts() {
    let focus = null;
    try {
      focus = focused();
    } catch {
      focus = null;
    }
    return { focus, fallbackTerminal: this.pinnedTerminal?.terminal || "", live: liveAddresses() };
  }

  /** Hand keyboard focus back to the active (or pinned) terminal via pane.focus. */
  focusTerminal() {
    const { focus, ...opts } = this.terminalFocusOpts();
    const cmd = terminalFocusCommand(focus, opts);
    if (!cmd) return false;
    run(cmd[0], cmd[1]);
    return true;
  }

  /** Layout-level commands (keys.json globals, palette): mode, drawer, Fleet (open_system), Dump. */
  handleAppCommand(name, cx) {
    const tree = readLayout();
    if (name === "focus") {
      if (this.role === "dump") this.dumpComposer?.text?.state?.focus?.();
      else this.focusHandle.focus();
    } else if (name === "refresh") {
      this.refresh(cx, { manual: true });
    } else if (name === "open_dump") {
      this.openDumpDialog();
    } else if (name === "toggle_mode") {
      runCommands(stageToggleCommands(tree, { ...this.terminalFocusOpts(), peek: peekOption() }));
    } else if (name === "toggle_drawer") {
      runCommands(panelToggleCommands(tree, "steer-drawer", this.terminalFocusOpts()));
    } else if (name === "open_actions") {
      if (this.role === "mission" || !isSteerLayout(tree)) {
        this.setMissionView("actions", cx);
      } else {
        publishNav({ action: "open_view", view: "actions", target: "mission" });
        runCommands(stageSelectCommands(tree, "triage", { peek: peekOption() }));
      }
    } else if (name === "open_system") {
      // The old "System" key (ctrl-shift-y) opens Fleet, which always lands on Agents.
      if (this.role === "mission" || !isSteerLayout(tree)) {
        this.setMissionView("agents", cx);
      } else {
        publishNav({ action: "open_view", view: "agents", target: "mission" });
        runCommands(stageSelectCommands(tree, "triage", { peek: peekOption() }));
      }
    }
    cx.notify();
  }

  client() {
    if (!this.config?.url) return null;
    return createClient({ url: this.config.url, token: this.token });
  }

  updateBadge() {
    try {
      const count = Array.isArray(this.items) ? this.items.length : 0;
      setBadge(count > 0 ? String(count) : null);
    } catch {
      // Non-macOS platforms ignore setBadge.
    }
    publishBadge(this);
  }

  dismissRelease(cx) {
    const api = this.client();
    if (!api || this.releaseDismissBusy || !this.releaseUpdate) return;
    const tag = this.releaseUpdate.tag;
    this.releaseDismissBusy = true;
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        await api.dismissRelease({ tag });
        if (this.releaseUpdate?.tag === tag) this.releaseUpdate = null;
        this.poller?.announceChange();
        this.refresh(cx);
      } catch (e) {
        this.error = e.message;
      } finally {
        this.releaseDismissBusy = false;
        cx.notify();
      }
    });
  }

  /** Apply one GET /api/state payload. */
  applyState(state) {
    this.hasLoadedOnce = true;
    this.releaseUpdate = state?.release_update || null;
    const prevOpenCount = Array.isArray(this.items) ? this.items.length : 0;
    this.items = Array.isArray(state?.items) ? state.items : [];
    if (prevOpenCount > 0 && this.items.length === 0 && this.shelves) {
      this.shelves.parked = false;
      this.shelves.waiting = false;
      this.shelves.snoozed = false;
    }
    this.parkedActions = Array.isArray(state?.parked_actions) ? state.parked_actions : [];
    const waiting = Array.isArray(state?.waiting) ? state.waiting : [];
    this.waiting = waiting.filter((w) => !this.hiddenWaiting.has(w.code));
    // Stale agent probes behind waiting[] keep un-probed rows in flight (core splitWorkingRows).
    this.waitingFresh = state?.waiting_meta?.fresh !== false;
    this.snoozed = Array.isArray(state?.snoozed) ? state.snoozed : [];
    this.workspaces = Array.isArray(state?.config?.workspaces) ? state.config.workspaces : this.workspaces;
    this.balanceDeck = mergeBalanceDeck(this.balanceDeck, state?.balance_deck);
    const pulse = state?.daily_pulse ?? state?.pulse;
    this.dailyPulse = Array.isArray(pulse) ? pulse : [];
    this.activeAlerts = Array.isArray(state?.active_alerts)
      ? state.active_alerts
      : this.items.filter((i) => i && i.alert_meta && typeof i.alert_meta === "object");
    this.catchupCooldowns = state?.catchup_cooldowns && typeof state.catchup_cooldowns === "object"
      ? state.catchup_cooldowns
      : {};
    updateHistoryBoundary(this.activity, state?.history_range_ends_at);
    this.recentStats = state?.recent_stats && typeof state.recent_stats === "object" ? state.recent_stats : this.recentStats;
    // Pick (or keep) the Balance Deck card here, in a handler: render() never writes localStorage.
    const cardIds = (this.balanceDeck.cards || []).map((c) => String(c.id));
    if (cardIds.length && !cardIds.includes(this.balanceCardId)) pickBalanceCard(this);
    if (this.role === "mission" && this.peekMode === "pinned") ensurePinnedTerminal(this, { persist: true });
  }

  visibleItems() {
    if (this.role === "mission" && this.missionView === "actions") {
      return actionFocusItems(this.items, this.parkedActions, {
        owner: this.activeOwner,
        sortDir: this.sortDir,
      });
    }
    const list = this.activeOwner === "all" ? this.items : this.items.filter((i) => i.owner === this.activeOwner);
    return this.sortDir ? sortItems(list, this.sortDir) : list;
  }

  /** Move the selection (j/k, row click). Mission Control's Detail canvas and the live agent
   * peek follow at once; in compact (<600px) single-column mode, row clicks drill into Detail
   * while j/k moves the list highlight unless already drilled in. */
  selectIndex(idx, cx, { drill = false } = {}) {
    const list = this.visibleItems();
    if (!list.length) return;
    this.selectedIdx = Math.max(0, Math.min(list.length - 1, Number(idx) || 0));
    if (this.scrollHandle && typeof this.scrollHandle.scroll_to_item === "function") {
      this.scrollHandle.scroll_to_item(this.selectedIdx);
    }
    const item = list[this.selectedIdx];
    if (this.role === "mission") {
      const compact = isCompactMissionWidth(this.missionWidth);
      const shouldDrill = drill || !compact || this.compactDrillOpen;
      this.openDetail(item.code, cx, { drill: shouldDrill });
      syncAgentPeek(this, item);
    } else if (this.detailCode) {
      this.openDetail(item.code, cx);
    }
    cx.notify();
  }

  /** Exit compact (<600px) single-column drill-in Detail back to the queue/activity list. */
  exitCompactDrill(cx) {
    this.compactDrillOpen = false;
    if (this.missionView === "agents" || this.missionView === "you") {
      this.closeDetail(cx);
      return;
    }
    this.fixOpenCode = null;
    this.followUpCode = null;
    this.closeReply(cx);
    cx?.notify?.();
  }

  /** Mission Control Detail canvas: the open Detail card, else the selected card. */
  missionDetailItem() {
    if (this.detailCode) return this.detailTarget();
    const list = this.visibleItems();
    return list.length ? list[Math.max(0, Math.min(list.length - 1, this.selectedIdx || 0))] : null;
  }

  /**
   * View grammar (the two doors): deck · actions · agents · machine · you, and you:later | you:history |
   * you:settings for a section of You. Every older name still lands (steer_bus jobForView): activity / fleet /
   * system → agents (Fleet always opens on Agents: no smart landing), live / playbooks → machine,
   * later / history / settings → you.
   */
  setMissionView(id, cx) {
    const raw = String(id || "");
    const view = raw === "actions" ? "actions" : (jobForView(raw) || "deck");
    if (view === "you") {
      const sec = youSectionForView(raw);
      if (sec) this.activity.segment = sec;
    }
    const isFleet = view === "agents" || view === "machine";
    if (isFleet) this.system.segment = view;
    const settingsShown = view === "you" && this.activity.segment === "settings";
    // The Routine Inspector lives in Machine: any other view closes it (handler only).
    if (this.system.inspector && view !== "machine") closeRoutineInspector(this, cx);
    // The priority editor lives in Agents' team rows: leaving Agents drops it, so triage keys work again.
    if (this.system.priorityEdit && view !== "agents") closePriorityEditor(this, cx, { quiet: true });
    if (this.role === "drawer") {
      if (settingsShown) {
        this.showSetup = true;
      } else if (this.config?.url && !this.setupError) {
        // Picking a job leaves Settings (a first-run setup with no server stays put).
        this.showSetup = false;
      }
      this.drawerTab = DRAWER_VIEWS.includes(view) ? view : "deck";
    } else if (isMissionView(view)) {
      this.missionView = view;
    }
    // Detail stays beside the Deck, Agents (a request in flight) and You (Later, History).
    if (this.detailCode && !["deck", "actions", "agents", "you"].includes(view)) this.closeDetail(cx);
    if (this.detailCode && settingsShown) this.closeDetail(cx);
    if (this.role === "mission") this.compactDrillOpen = false;
    if (this.role === "mission" && (view === "actions" || view === "deck")) {
      this.selectedIdx = 0;
      if (this.detailCode) {
        const list = this.visibleItems();
        if (!list.some((a) => a.code === this.detailCode)) this.closeDetail(cx);
      }
    }
    // Reopening visible History refreshes its range, including automatically paged rows.
    if (view === "you") refreshActivity(this, cx, 0);
    // Agents draws its team rows from /api/system as well as Machine.
    if (isFleet) this.loadSystem(cx, { refresh: false });
    if (settingsShown && this.config?.url) this.setupUrlInput.set_value(this.config.url);
    // The top bar fills (or underlines) the job this view now shows.
    if (!checking()) publishBadge(this);
    cx.notify();
  }

  /** True when `(owner, id)` is currently present in the live Playbooks list. */
  hasLiveRoutine(owner, id) {
    return Boolean(findSystemRoutine(this.system?.data, this.system?.presetPending, owner, id));
  }

  /** Jump from a card's quiet Playbook provenance tag directly into its Routine Inspector. */
  openPlaybook(owner, id, cx) {
    if (!this.hasLiveRoutine(owner, id)) return false;
    this.setMissionView("machine", cx);
    return openRoutineInspector(this, owner, id, cx);
  }

  /** The job this view shows, for the top bar: deck · agents · machine · you (Settings is You's). */
  currentJob() {
    if (this.role === "mission") return missionJob(this.missionView);
    if (this.role !== "drawer") return "";
    if (this.showSetup) return "you";
    return DRAWER_VIEWS.includes(this.drawerTab) ? this.drawerTab : "deck";
  }

  setOwnerFilter(owner, cx) {
    this.activeOwner = owner === "all" ? "all" : String(owner || "all");
    this.selectedIdx = 0;
    this.compactDrillOpen = false;
    if (this.role === "mission" && this.detailCode) this.closeDetail(cx);
    cx.notify();
  }

  toggleSort(cx) {
    this.sortDir = this.sortDir === "oldest" ? "newest" : "oldest";
    this.selectedIdx = 0;
    cx.notify();
  }

  setPeekMode(mode, cx) {
    return setPeekMode(this, mode, cx);
  }

  snapBackToPinned(cx) {
    return snapBackToPinned(this, cx);
  }

  pinCurrentTerminal(cx) {
    return pinCurrentTerminal(this, cx);
  }

  /** Quiet strip "N parked in My Actions": open the shelf (and the Deck view). */
  jumpToMyActions(cx) {
    this.shelves.parked = true;
    if (this.role === "mission") this.missionView = "deck";
    else this.drawerTab = "deck";
    const first = this.parkedActions[0];
    if (first && this.role === "mission") this.openDetail(first.code, cx);
    cx.notify();
  }

  /** Quiet strip team row: its blocking card (that team's, by owner and code), else Agents with that team expanded. */
  openPulseTeam(row, cx) {
    // Whatever the team's state (waiting, moving, spinning, down), the jump is to (its owner, its code). A row
    // that cannot name its workspace opens the team instead: never a card found by code alone.
    if (row?.blockingCode && row.blockingOwner) {
      this.openCardFromSystem(row.blockingCode, cx, row.blockingOwner);
      return;
    }
    if (row?.owner && /^[a-z0-9][a-z0-9_-]{0,31}$/.test(String(row.owner))) this.system.openTiles.add(`team:${row.owner}`);
    this.setMissionView("agents", cx);
  }

  /**
   * System "Open card" and a waiting team's line: back to the Deck view with that card in Detail, so the Detail
   * is on screen (Live shows none). `owner` names the workspace when the caller knows it: a code can exist in
   * two workspaces, and Detail then opens that one's card or nothing.
   */
  openCardFromSystem(code, cx, owner) {
    // A card is opened only as (workspace, code). With no workspace this stays on System and asks for nothing.
    if (typeof owner !== "string" || !owner) return;
    if (this.role === "mission") this.missionView = "deck";
    else this.drawerTab = "deck";
    this.openDetail(code, cx, { owner });
  }

  /** Apply one shared("steer.nav") signal (link handler, sidebar badge, top bar). */
  applyNav(nav, cx) {
    if (nav.action === "open_workspace") {
      if (this.role === "mission") this.missionView = "deck";
      else this.drawerTab = "deck";
      this.setOwnerFilter(nav.owner, cx);
    } else if (nav.action === "open_view") {
      this.setMissionView(nav.view, cx);
    } else if (nav.action === "open_card") {
      if (this.role === "mission") this.missionView = "deck";
      else this.drawerTab = "deck";
      // A card hidden by the current workspace filter: show all so the rail can select it.
      if (this.activeOwner !== "all" && this.items.some((i) => i.code === nav.code && i.owner !== this.activeOwner)) {
        this.activeOwner = "all";
      }
      const idx = this.visibleItems().findIndex((i) => i.code === nav.code);
      if (idx >= 0) this.selectIndex(idx, cx);
      else this.openDetail(nav.code, cx);
    }
    // Never steal GPUI keyboard focus from the terminal on top-bar/sidebar/link nav signals;
    // explicit `focus` commands (`pane.go`) and modal dialogs still claim focus intentionally.
    cx.notify();
  }

  /** The Balance Deck empty state (used by the drawer list and the Mission Control canvas). */
  renderEmptyState(t) {
    return renderBalanceDeck(this, t);
  }

  /** While any text field is open, single-key triage shortcuts stay off. */
  isTextEntryOpen() {
    return Boolean(
      this.replyOpenCode ||
      this.fixOpenCode ||
      this.followUpCode ||
      this.downvote ||
      this.system?.priorityEdit ||
      this.showSetup ||
      Boolean(this.activity?.searchOpen) ||
      (this.role === "mission" && this.missionView === "you" && this.activity?.segment === "settings"),
    );
  }

  handleEscape(cx) {
    if (this.downvote) return this.closeDownvote(cx), true;
    if (this.system.priorityEdit) return closePriorityEditor(this, cx), true;
    if (this.fixOpenCode) return this.toggleFixResend(this.fixOpenCode, cx), true;
    if (this.followUpCode) return this.toggleFollowUp(this.followUpCode, cx), true;
    if (this.replyOpenCode) return this.closeReply(cx), true;
    if (this.snoozeOpenCode) return this.toggleSnooze(this.snoozeOpenCode, cx), true;
    if (this.role === "mission" && isCompactMissionWidth(this.missionWidth) && this.compactDrillOpen) {
      this.exitCompactDrill(cx);
      return true;
    }
    if (this.detailCode) {
      if (this.role !== "mission") return this.closeDetail(cx), true;
      const offList = this.missionView === "agents" || this.missionView === "you"
        || !this.visibleItems().some((row) => row?.code === this.detailCode);
      if (offList) return this.closeDetail(cx), true;
    }
    const systemShown = this.role === "mission" ? this.missionView === "machine" : this.drawerTab === "machine";
    if (this.system.inspector && systemShown) return closeRoutineInspector(this, cx), true;
    // Top-level Esc hands keyboard focus straight back to the terminal.
    return this.focusTerminal();
  }

  refresh(cx, { manual = false } = {}) {
    if (this.closed || this.pollInFlight || (manual && this.manualRefreshState === "loading") || !this.config) return;
    const api = this.client();
    if (!api) return;
    this.pollInFlight = true;
    this.loading = true;
    const mSeq = manual ? ++this.manualRefreshSeq : this.manualRefreshSeq;
    const startedMs = manual ? Date.now() : 0;
    if (manual) this.manualRefreshState = "loading";
    cx.notify();

    cx.spawn(async (cx) => {
      let ok = false;
      try {
        const state = await api.getState({ deckRev: this.balanceDeck.rev });
        if (this.closed) return;
        const inMissionQueue = this.role === "mission" && (this.missionView === "deck" || this.missionView === "actions");
        const detailWasVisible = Boolean(
          inMissionQueue && this.detailCode && (
            this.visibleItems().some((i) => i.code === this.detailCode)
            || this.parkedActions.some((i) => i.code === this.detailCode)
          )
        );
        this.applyState(state);
        this.error = "";
        this.syncOffline = false;
        this.lastSyncedAt = new Date().toISOString();
        this.poller?.noteFreshState(stateSignature(this));

        // Keep active workspace filter valid when counts drop to zero.
        const pool = this.role === "mission" && this.missionView === "actions"
          ? actionFocusItems(this.items, this.parkedActions, { owner: "all", sortDir: null })
          : this.items;
        if (this.activeOwner !== "all" && !pool.some((i) => i.owner === this.activeOwner)) {
          this.activeOwner = "all";
        }
        if (
          detailWasVisible
          && this.role === "mission"
          && (this.missionView === "deck" || this.missionView === "actions")
          && this.detailCode
          && !this.isFollowUpOccupied(this.detailCode)
          && this.replyOpenCode !== this.detailCode
          && !this.visibleItems().some((i) => i.code === this.detailCode)
          && !this.parkedActions.some((i) => i.code === this.detailCode)
        ) {
          this.closeDetail(cx);
        }
        this.selectedIdx = Math.max(0, Math.min(this.selectedIdx, this.visibleItems().length - 1));
        this.updateBadge();
        // While You is showing, each poll keeps an unpaged History ledger (and its count) current.
        if (this.currentJob() === "you") refreshActivity(this, cx);

        // Refresh open Detail card if still viewing one.
        if (this.detailCode) {
          try {
            const [code, owner] = [this.detailCode, this.detailOwner];
            const full = await api.getItem(code, owner);
            if (!this.closed && full && this.detailCode === code && this.detailOwner === owner) {
              this.detailItem = full;
              this.media.ensureItem(this, full, cx);
            }
          } catch {
            // Keep existing detail snapshot if transient fetch fails.
          }
        }
        ok = true;
      } catch (err) {
        if (this.closed) return;
        this.hasLoadedOnce = true;
        if (manual && mSeq === this.manualRefreshSeq) this.manualRefreshState = "idle";
        if (err?.isAuth) {
          this.showSetup = true;
          this.setupError = err.message || "Authentication required.";
          this.purgeMediaCache(this.config);
        } else {
          this.error = err?.message || "Could not sync with Steer.";
          this.syncOffline = !err?.status;
          publishBadge(this);
        }
      } finally {
        this.pollInFlight = false;
        this.loading = false;
        if (!this.closed && manual && mSeq === this.manualRefreshSeq) {
          if (ok) {
            const waitMs = Math.max(0, 350 - (Date.now() - startedMs));
            const showDone = (cx) => {
              if (this.closed || mSeq !== this.manualRefreshSeq) return;
              this.manualRefreshState = "done";
              cx.notify();
              if (typeof cx?.timer?.after === "function") {
                cx.timer.after(1200, (cx) => {
                  if (this.closed || mSeq !== this.manualRefreshSeq) return;
                  this.manualRefreshState = "idle";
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
            this.manualRefreshState = "idle";
          }
        }
        if (!this.closed) cx.notify();
      }
    });
  }

  /**
   * Open Detail on one card. `owner` is the workspace of the row that was opened (a History row passes its own): a
   * code can exist in two workspaces, and Detail then shows that workspace's card or nothing, never the other one.
   */
  openDetail(code, cx, { drill = true, owner = "" } = {}) {
    if (code !== this.detailCode) this.threadEarlierCode = null;
    this.detailCode = code;
    this.detailOwner = owner;
    this.detailItem = this.findLocalItem(code, owner);
    this.snoozeOpenCode = null;
    if (this.role === "mission" && drill) this.compactDrillOpen = true;
    if (this.role === "mission" && this.detailItem) syncAgentPeek(this, this.detailItem);
    // Media downloads start here (a handler), never in render(); MediaCache dedupes in-flight work.
    if (this.detailItem) this.media.ensureItem(this, this.detailItem, cx);
    cx.notify();

    const api = this.client();
    if (!api) return;
    cx.spawn(async (cx) => {
      try {
        const full = await api.getItem(code, owner);
        if (!this.closed && this.detailCode === code && this.detailOwner === owner && full) {
          this.detailItem = full;
          if (this.role === "mission") syncAgentPeek(this, full);
          this.media.ensureItem(this, full, cx);
          cx.notify();
        }
      } catch {
        // Keep local item preview. A workspace's row with no card to show (gone, or refused) closes instead.
        if (owner && !this.closed && this.detailCode === code && this.detailOwner === owner && !this.detailItem) this.closeDetail(cx);
      }
    });
  }

  closeDetail(cx) {
    this.detailCode = null;
    this.detailOwner = "";
    this.detailItem = null;
    this.compactDrillOpen = false;
    this.fixOpenCode = null;
    this.followUpCode = null;
    this.closeReply(cx);
    refreshActivity(this, cx, 0);
    cx.notify();
  }

  /**
   * The card the open Detail stands for: the fetched card, else the cached card of the workspace Detail was opened
   * for. While a History row's own card is still loading this is null. It is never the cached card of another
   * workspace that happens to share the code, so no shortcut, preview or Lightbox can act on that one.
   */
  detailTarget() {
    return this.detailItem || this.findLocalItem(this.detailCode, this.detailOwner);
  }

  /** A cached card by code. The open Detail's code always means its own workspace (detailOwner), for every caller. */
  findLocalItem(code, owner = code === this.detailCode ? this.detailOwner : "") {
    const hit = (i) => i.code === code && (!owner || i.owner === owner);
    return this.items.find(hit)
      || this.parkedActions.find(hit)
      || this.snoozed.find(hit)
      || this.waiting.find(hit)
      || null;
  }

  openReply(code, cx) {
    if (this.replyOpenCode === code) {
      this.closeReply(cx);
      return;
    }
    if (this.replyOpenCode) {
      writeLocalText(`steer:reply-draft:${this.replyOpenCode}`, this.replyInput.value());
    }
    this.replyOpenCode = code;
    this.snoozeOpenCode = null;
    this.ensureAttachmentSet(this.replyAttachments, code);
    const draft = readLocalText(`steer:reply-draft:${code}`);
    this.replyInput.set_value(draft);
    if (typeof this.replyInput.focus === "function") this.replyInput.focus();
    cx.notify();
  }

  closeReply(cx) {
    if (this.replyOpenCode) {
      writeLocalText(`steer:reply-draft:${this.replyOpenCode}`, this.replyInput.value());
      this.restoreTriageFocus(this.replyInput);
    }
    this.replyOpenCode = null;
    cx.notify();
  }

  /** Per-card composer attachments, created from open handlers so render() only reads them. */
  ensureAttachmentSet(map, code) {
    if (!code) return null;
    if (!Object.prototype.hasOwnProperty.call(map, code)) map[code] = new AttachmentSet();
    return map[code];
  }

  /**
   * The typed reply and its attachments are cleared only after the server accepts it;
   * errors and 409s keep both.
   */
  submitReply(item, decisionKind, cx) {
    const note = this.replyInput.value().trim();
    const atts = Object.prototype.hasOwnProperty.call(this.replyAttachments, item.code) ? this.replyAttachments[item.code] : null;
    const files = decisionKind === "steer" && atts ? atts.payload() : [];
    if (atts?.busy || (!note && !files.length)) return;
    writeLocalText(`steer:reply-draft:${item.code}`, this.replyInput.value());
    this.handleDecide(item, decisionKind, note, cx, {
      intent: decisionKind === "steer" ? "steer" : "",
      attachments: files,
      onSuccess: () => {
        writeLocalText(`steer:reply-draft:${item.code}`, "");
        if (files.length) delete this.replyAttachments[item.code];
        if (this.replyOpenCode === item.code) {
          this.replyInput.set_value("");
          this.replyOpenCode = null;
          this.restoreTriageFocus(this.replyInput);
        }
      },
    });
  }

  toggleSnooze(code, cx) {
    this.snoozeOpenCode = this.snoozeOpenCode === code ? null : code;
    this.replyOpenCode = null;
    cx.notify();
  }

  toggleShelf(key, cx) {
    this.shelves[key] = !this.shelves[key];
    cx.notify();
  }

  handleCopy(copyKey, text, cx) {
    cx.spawn(async (cx) => {
      const ok = await copyToClipboard(text, cx);
      if (this.closed || !ok) return;
      this.copiedKey = copyKey;
      cx.notify();
      cx.timer.after(COPY_FEEDBACK_MS, (cx) => {
        if (!this.closed && this.copiedKey === copyKey) {
          this.copiedKey = null;
          cx.notify();
        }
      });
    });
  }

  /**
   * 1-click handoff of a Steer card to the pinned (or focused) agent terminal via direct argv
   * `exec("env", ["-u", "HC_TERMINAL_ID", "-u", "HC_SCOPE", "hc", "send", terminal, message])`.
   * Fixed code-only prompt (zero untrusted card text, zero shell), double-click guarded per card
   * until the send settles. `hc send` waits for unsent text in the target's text box, so a slow
   * send says it is waiting, and a timeout never claims the message did not arrive.
   */
  handleCardHandoff(item, cx) {
    const code = String(item?.code || "").trim();
    if (!code || this.closed || this.handoffBusy.has(code)) return false;
    const target = resolveHandoffTarget(this);
    const spec = buildCardHandoffExec(target?.terminal, item);
    if (!target || !spec) {
      notify({ title: "Steer", body: "Pin or focus a valid terminal before handing off a card.", level: "info", timeout: 2500 });
      return false;
    }
    const send = { toast: null, slow: false };
    this.handoffBusy.set(spec.code, send);
    cx?.notify?.();
    const sentKey = `${spec.code}:${spec.terminal}`;
    const targetLabel = target.label || spec.terminal;
    cx.spawn(async (cx) => {
      const startedAt = Date.now();
      const slowTimer = cx.timer.after(HANDOFF_SLOW_MS, () => {
        if (this.closed || this.handoffBusy.get(spec.code) !== send) return;
        send.slow = true;
        send.toast = notify({
          title: "Steer",
          body: `Still sending ${spec.code}. Waiting for the text box in ${targetLabel} to clear…`,
          level: "info",
          timeout: HANDOFF_TIMEOUT_MS,
        });
      });
      let res = null;
      let failure = null;
      try {
        res = await exec(spec.cmd, spec.args, { timeout: HANDOFF_TIMEOUT_MS });
      } catch (err) {
        failure = err || new Error("");
      } finally {
        slowTimer?.cancel?.();
        this.handoffBusy.delete(spec.code);
        this.closeHandoffToast(send);
      }
      if (this.closed) return;
      if (res?.code === 0) {
        const live = isLiveAddress(spec.terminal);
        // After a wait the operator may be typing elsewhere: offer the jump instead of taking focus.
        if (live && !send.slow) run("pane.focus", { terminal: spec.terminal });
        notify({
          title: "Steer",
          body: `Sent ${spec.code} → ${targetLabel}`,
          level: "info",
          timeout: 2500,
          ...(live && send.slow ? { action: { name: "pane.focus", args: { terminal: spec.terminal } } } : {}),
        });
        this.handoffSentKey = sentKey;
        cx.timer.after(2500, (cx) => {
          if (!this.closed && this.handoffSentKey === sentKey) {
            this.handoffSentKey = null;
            cx.notify();
          }
        });
      } else if (failure && isHandoffTimeout(failure, Date.now() - startedAt)) {
        notify({ title: "Steer", body: `Timed out waiting for ${targetLabel}; check the terminal before trying ${spec.code} again.`, level: "warning", timeout: 8000 });
      } else {
        const reason = failure ? handoffErrorText(failure) : handoffFailureReason(res);
        notify({ title: "Steer", body: `Could not send ${spec.code} to ${targetLabel}: ${reason}`, level: "error", timeout: 8000 });
      }
      cx.notify();
    });
    return true;
  }

  /** Take down a send's waiting toast once the send settles or the view closes. */
  closeHandoffToast(send) {
    if (send.toast) closeOverlay(send.toast);
    send.toast = null;
  }

  /**
   * One pipe for 1-click setup / fix rows: the fixed registry prompt (steer_core SETUP_PROMPTS or
   * auditFixPrompt, never payload text) goes to the System team through the existing
   * POST /api/dump (owner = the System id, 6s Undo), so the request shows up in Working under
   * `>_ System`. The per-key guard is released the moment the POST settles, before the
   * non-blocking state refresh. Offline, signed out or with no System team: Copy prompt.
   * The terminal peek moves to the System orchestrator; the pinned terminal is untouched (it
   * stays for card handoff, `x`).
   */
  handlePromptAction({ kind, id }, cx) {
    const message = kind === "setup" ? setupPrompt(id) : kind === "needs" && id === "all" ? auditAllNeedsPrompt(needsYouModel(this.system.data).allIds) : auditFixPrompt(kind, id);
    if (!message || this.closed) return false;
    const key = `${kind}:${id}`;
    const target = this.promptTarget();
    const api = target ? this.client() : null;
    if (!api || this.promptCopyKeys.has(key)) {
      this.handleCopy(`prompt:${key}`, message, cx);
      return true;
    }
    if (this.promptBusyKeys.has(key)) return false;
    this.promptBusyKeys.add(key);
    cx?.notify?.();
    cx.spawn(async (cx) => {
      let res = null;
      let failure = null;
      try {
        res = await api.dump({ text: message, owner: target.owner, delaySeconds: 6 });
      } catch (err) {
        failure = err || new Error("request failed");
      } finally {
        // Release the in-flight guard as soon as the POST settles, before any refresh.
        this.promptBusyKeys.delete(key);
      }
      if (this.closed) return;
      if (failure || (res && res.status === "held")) {
        if (failure?.isAuth) {
          this.handleMutationError(failure, "Could not ask System.", cx);
          return;
        }
        if (kind === "needs") this.promptCopyKeys.add(key);
        // Offline (or the server refused it): the same fixed prompt goes to the clipboard instead.
        this.handleCopy(`prompt:${key}`, message, cx);
        notify({
          title: "Steer",
          body: failure && !failure.status ? `Offline — prompt copied for ${target.label}` : `Couldn't ask ${target.label} · prompt copied`,
          level: "warning",
          timeout: 3500,
        });
        cx.notify();
        return;
      }
      this.promptSentKey = key;
      cx.timer.after(2500, (cx) => {
        if (!this.closed && this.promptSentKey === key) {
          this.promptSentKey = null;
          cx.notify();
        }
      });
      this.showUndo(makeUndoEntry("dump", {
        codes: res?.undo_codes,
        undoToken: res?.undo_token,
        label: `Asked ${target.label}`,
      }), cx);
      syncAgentPeek(this, { owner: target.owner, target_agent: `${target.owner}-orchestrator` }, { force: true });
      this.refresh(cx);
    });
    return true;
  }

  /**
   * Where a 1-click setup / fix prompt goes: { owner, label } for the System team (or the only
   * workspace), else null (offline, signed out, or no System team: the rows offer Copy prompt).
   */
  promptTarget() {
    if (this.syncOffline || !this.config) return null;
    const ws = Array.isArray(this.workspaces) ? this.workspaces : [];
    const owner = systemOwnerId(ws) || (ws.length === 1 ? String(ws[0]?.id || "") : "");
    return owner ? { owner, label: workspaceLabel(owner, ws) } : null;
  }

  /** Show the universal 6s Undo bar for any undoable entry (see undo.js). */
  showUndo(entry, cx) {
    if (!entry) return;
    const prev = this.undoEntry;
    if (prev && prev.kind === "waiting") this.commitWaitingDismiss(prev.code, cx);
    if (prev && prev.kind === "nudge") this.commitNudgeWaiting(prev.code, cx);
    const seq = ++this.undoSeq;
    this.undoEntry = { ...entry, seq };
    // Every undoable mutation lands here: let the other Steer views resync once.
    this.poller?.announceChange();
    cx.notify();
    cx.timer.after(UNDO_WINDOW_MS, (cx) => {
      if (this.closed || !this.undoEntry || this.undoEntry.seq !== seq) return;
      const expired = this.undoEntry;
      this.undoEntry = null;
      if (expired.kind === "waiting") this.commitWaitingDismiss(expired.code, cx);
      if (expired.kind === "nudge") this.commitNudgeWaiting(expired.code, cx);
      if (this.role === "dump" && (expired.kind === "dump" || expired.kind === "decision")) this.closeDumpDialog();
      cx.notify();
    });
  }

  handleDecide(item, decision, note, cx, { onSuccess = null, attachments = [], intent = "", targetProvider = "" } = {}) {
    const api = this.client();
    if (!api || !item?.code) return;
    this.busyCode = item.code;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        const res = await api.decide({
          code: item.code,
          decision,
          note,
          delaySeconds: 6,
          expectedRevision: Number.isInteger(item.revision_count) ? item.revision_count : null,
          attachments,
          intent,
          targetProvider,
        });
        if (this.closed) return;
        this.busyCode = null;
        // HS267: credential-filter hold preserves the reply draft & attachments in place.
        if (res && res.status === "held") {
          this.error = HELD_DRAFT_MSG;
          cx.notify();
          return;
        }
        this.snoozeOpenCode = null;
        if (onSuccess) onSuccess();
        if (this.detailCode === item.code) {
          this.detailCode = null;
          this.detailItem = null;
          this.compactDrillOpen = false;
        }
        // The server resolves "auto" to a concrete family; the bar names whoever it picked.
        const provider = String(res?.target_provider || targetProvider || "");
        const summary = intentUndoSummary(intent, { provider, team: workspaceLabel(item.owner, this.workspaces) });
        const entry = makeUndoEntry("decision", {
          code: item.code,
          decisionId: res?.decision_id || res?.item?.decision_id || "",
          label: summary || decisionUndoLabel(decision, item.code, note),
          intent,
          review: REVIEW_INTENTS.includes(intent) ? { intent, provider } : null,
          owner: item.owner,
        });
        if (entry) this.showUndo(entry, cx);
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.handleMutationError(err, "Action failed.", cx);
      }
    });
  }

  handleUndo(cx) {
    const entry = this.undoEntry;
    const api = this.client();
    if (!entry || !api) return;
    this.undoEntry = null;
    if (entry.kind === "preset") {
      // Optimistic like the original switch; rolls back with an error if the PUT fails.
      undoPreset(this, entry, cx);
      cx.notify();
      return;
    }
    if (entry.kind === "waiting") {
      this.hiddenWaiting.delete(entry.code);
    }
    if (entry.kind === "nudge") {
      this.nudgePending.delete(entry.code);
    }
    // Undo of a review sent from the Refine… dialog puts its note back in the composer.
    if (entry.kind === "decision" && this.role === "dump" && this.dumpComposer?.context?.review) {
      this.dumpComposer.text.state.set_value(entry.note || "");
    }
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        const res = await runUndo(api, entry);
        if (this.closed) return;
        this.poller?.announceChange();
        if (entry.kind === "dump" && this.dumpComposer && entry.draft) {
          this.dumpComposer.restore(entry.draft);
          cx.notify();
        } else if (entry.kind === "dump" && entry.draft && entry.draft.parentCode) {
          this.applyFollowUpUndoDraft(entry.draft);
          cx.notify();
        }
        if (!res.local || entry.kind === "waiting") this.refresh(cx);
        if (entry.kind === "delivery") this.loadSystem(cx);
        if (entry.kind === "nudge") cx.notify();
      } catch (err) {
        if (!this.closed) {
          const msg = err?.status === 409 ? "Already sent — too late to undo." : (err?.message || "Could not undo.");
          this.error = msg;
          if (this.dumpComposer) this.dumpComposer.error = msg;
          cx.notify();
        }
      }
    });
  }

  handleParkAction(item, parked, cx) {
    const api = this.client();
    if (!api || !item?.code) return;
    this.busyCode = item.code;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        await api.parkAction({ code: item.code, parked });
        if (this.closed) return;
        this.busyCode = null;
        if (parked) this.shelves.parked = true;
        this.showUndo(makeUndoEntry("park", {
          code: item.code,
          parked,
          label: parked ? `Saved for later (${item.code})` : `Moved to deck (${item.code})`,
        }), cx);
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.error = err?.message || "Could not update action shelf.";
        cx.notify();
      }
    });
  }

  handleSnooze(item, preset, cx) {
    const api = this.client();
    if (!api || !item?.code) return;
    this.busyCode = item.code;
    this.snoozeOpenCode = null;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        const res = await api.snooze({ code: item.code, preset });
        if (this.closed) return;
        this.busyCode = null;
        this.showUndo(makeUndoEntry("snooze", {
          code: item.code,
          label: `Snoozed ${preset} (${item.code})`,
          snoozedUntil: res?.snoozed_until || null,
          snoozeToken: res?.snooze_token || null,
        }), cx);
        if (this.detailCode === item.code) {
          this.detailCode = null;
          this.detailItem = null;
          this.compactDrillOpen = false;
        }
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.error = err?.message || "Snooze failed.";
        cx.notify();
      }
    });
  }

  handleUnsnooze(item, cx) {
    const api = this.client();
    if (!api || !item?.code) return;
    this.busyCode = item.code;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        await api.unsnooze({
          code: item.code,
          expectedSnoozedUntil: item.snoozed_until || null,
          expectedSnoozeToken: item.snooze_token || null,
        });
        if (this.closed) return;
        this.busyCode = null;
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.error = err?.message || "Wake failed.";
        cx.notify();
      }
    });
  }

  /** D213: show "Nudged" now; the nudge is sent only after the 6s Undo window (Undo sends nothing). */
  handleNudgeWaiting(code, cx) {
    if (!code || this.nudgePending.has(code)) return;
    const row = (this.waiting || []).find((w) => w.code === code);
    const who = row?.owner ? String(row.owner) : code;
    this.nudgePending.add(code);
    this.showUndo(makeUndoEntry("nudge", { code, label: `Nudged ${who}` }), cx);
  }

  commitNudgeWaiting(code, cx) {
    const api = this.client();
    if (!api || !this.nudgePending.has(code)) return;
    cx.spawn(async (cx) => {
      try {
        await api.nudgeWaiting({ code });
        if (this.closed) return;
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.error = err?.message || "Nudge failed.";
        cx.notify();
      } finally {
        if (!this.closed) {
          this.nudgePending.delete(code);
          cx.notify();
        }
      }
    });
  }

  /** Hide from Working locally now; the server dismiss is sent only after the 6s Undo window. */
  handleDismissWaiting(code, cx) {
    if (!code) return;
    this.hiddenWaiting.add(code);
    this.waiting = this.waiting.filter((w) => w.code !== code);
    if (this.detailCode === code) {
      this.detailCode = null;
      this.detailItem = null;
    }
    this.showUndo(makeUndoEntry("waiting", { code, label: `Hidden from Waiting (${code})` }), cx);
  }

  commitWaitingDismiss(code, cx) {
    const api = this.client();
    if (!api || !this.hiddenWaiting.has(code)) return;
    cx.spawn(async (cx) => {
      try {
        await api.dismissWaiting({ code });
      } catch (err) {
        if (this.closed) return;
        this.hiddenWaiting.delete(code);
        this.error = err?.message || "Dismiss failed.";
        cx.notify();
        this.refresh(cx);
      }
    });
  }

  requestWorkspaceCatchup(owner, cx) {
    const api = this.client();
    if (!api || !owner || this.catchupBusy) return;
    this.catchupBusy = owner;
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        const res = await api.requestWorkspaceCatchup(owner);
        if (this.closed) return;
        if (res?.cooldown_until) this.catchupCooldowns = { ...this.catchupCooldowns, [owner]: res.cooldown_until };
        const n = Array.isArray(res?.waiting_codes) ? res.waiting_codes.length : 0;
        notify({
          title: "Steer",
          body: n ? `Asked ${owner} to catch you up on ${n} request${n === 1 ? "" : "s"}` : `Asked ${owner} for a status card`,
          level: "info",
          timeout: 2500,
        });
      } catch (err) {
        if (this.closed) return;
        if (err?.status === 429 && err?.data?.cooldown_until) {
          this.catchupCooldowns = { ...this.catchupCooldowns, [owner]: err.data.cooldown_until };
          notify({ title: "Steer", body: `Already asked ${owner} · catch-up on its way`, level: "info", timeout: 2500 });
        } else {
          this.handleMutationError(err, "Catch-up request failed.", cx);
          if (!err?.isAuth) {
            const offline = !err?.status;
            notify({
              title: "Steer",
              body: offline ? `Offline — couldn't reach ${owner}` : `Couldn't ask ${owner}: ${err?.message || "request failed"}`,
              level: "warning",
              timeout: 3500,
            });
          }
        }
      } finally {
        if (!this.closed) {
          this.catchupBusy = null;
          cx.notify();
        }
      }
    });
  }

  /** Quick-Steer chip: send a fixed steer note, or prefill the composer for "<A> + note…". */
  applyQuickSteer(item, chip, cx) {
    if (!item || !chip) return;
    if (chip.send) {
      this.replyOpenCode = null;
      this.handleDecide(item, "steer", chip.note, cx, { intent: chip.intent, targetProvider: chip.review ? chip.provider : "" });
      return;
    }
    if (this.replyOpenCode !== item.code) this.openReply(item.code, cx);
    this.replyInput.set_value(seedReplyDraft(chip.note, this.replyInput.value()));
    if (typeof this.replyInput.focus === "function") this.replyInput.focus();
    cx.notify();
  }

  toggleFixResend(code, cx) {
    this.fixOpenCode = this.fixOpenCode === code ? null : code;
    if (this.fixOpenCode) {
      this.fixInput.set_value("");
      if (typeof this.fixInput.focus === "function") this.fixInput.focus();
    } else {
      this.restoreTriageFocus(this.fixInput);
    }
    cx.notify();
  }

  submitFixResend(item, cx) {
    const api = this.client();
    if (!api || !item?.code) return;
    const note = this.fixInput.value().trim();
    this.busyCode = item.code;
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        const res = await api.fixResend({ code: item.code, note });
        if (this.closed) return;
        this.busyCode = null;
        this.fixOpenCode = null;
        this.fixInput.set_value("");
        this.restoreTriageFocus(this.fixInput);
        notify({
          title: "Steer",
          body: res?.already_flagged ? `${item.code} was already flagged` : `Sent ${item.code} back for a clean resend`,
          level: "info",
          timeout: 2500,
        });
        if (res?.cleared_from_deck && this.detailCode === item.code) {
          this.detailCode = null;
          this.detailItem = null;
        }
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.handleMutationError(err, "Fix & resend failed.", cx);
      }
    });
  }

  toggleFollowUp(code, cx) {
    this.followUpCode = this.followUpCode === code ? null : code;
    if (this.followUpCode) {
      this.ensureAttachmentSet(this.followUpAttachments, code);
      this.followUpInput.set_value(readLocalText(`steer:followup-draft:${code}`));
      if (typeof this.followUpInput.focus === "function") this.followUpInput.focus();
    } else {
      writeLocalText(`steer:followup-draft:${code}`, this.followUpInput.value());
      this.restoreTriageFocus(this.followUpInput);
    }
    cx.notify();
  }

  /** True when a card's follow-up composer already holds live edits, files, or an active send. */
  isFollowUpOccupied(code) {
    if (!code) return false;
    if (this.busyCode === code) return true;
    const atts = Object.prototype.hasOwnProperty.call(this.followUpAttachments, code) ? this.followUpAttachments[code] : null;
    if (atts && (atts.busy || atts.count > 0)) return true;
    if (this.followUpCode === code) return Boolean(this.followUpInput.value().trim());
    return Boolean(readLocalText(`steer:followup-draft:${code}`).trim());
  }

  /** Restore a cancelled follow-up draft in place when empty, or stash it so newer edits are never lost. */
  applyFollowUpUndoDraft(draft) {
    const code = String(draft?.parentCode || "").trim();
    if (!code) return { restoredInPlace: false, stashed: false };
    const safeDraft = {
      parentCode: code,
      text: String(draft.text || ""),
      attachments: Array.isArray(draft.attachments) ? draft.attachments.map((f) => ({ ...f })) : [],
    };
    if (this.detailCode === code && !this.isFollowUpOccupied(code)) {
      this.followUpCode = code;
      this.followUpInput.set_value(safeDraft.text);
      writeLocalText(`steer:followup-draft:${code}`, safeDraft.text);
      const set = this.ensureAttachmentSet(this.followUpAttachments, code);
      set.restore(safeDraft.attachments);
      if (typeof this.followUpInput.focus === "function") this.followUpInput.focus();
      return { restoredInPlace: true, stashed: false };
    }
    if (!Object.prototype.hasOwnProperty.call(this.stashedFollowUps, code)) {
      this.stashedFollowUps[code] = [];
    }
    this.stashedFollowUps[code].push(safeDraft);
    return { restoredInPlace: false, stashed: true };
  }

  restoreStashedFollowUp(code, idx, cx) {
    if (!code || !Object.prototype.hasOwnProperty.call(this.stashedFollowUps, code)) return false;
    const list = this.stashedFollowUps[code];
    if (!Array.isArray(list) || idx < 0 || idx >= list.length) return false;
    if (this.isFollowUpOccupied(code)) {
      this.error = "Clear or send your current follow-up draft before restoring.";
      cx.notify();
      return false;
    }
    const [draft] = list.splice(idx, 1);
    if (!list.length) delete this.stashedFollowUps[code];
    this.followUpCode = code;
    this.followUpInput.set_value(String(draft.text || ""));
    writeLocalText(`steer:followup-draft:${code}`, String(draft.text || ""));
    const set = this.ensureAttachmentSet(this.followUpAttachments, code);
    set.restore(draft.attachments);
    if (typeof this.followUpInput.focus === "function") this.followUpInput.focus();
    this.error = "";
    cx.notify();
    return true;
  }

  discardStashedFollowUp(code, idx, cx) {
    if (!code || !Object.prototype.hasOwnProperty.call(this.stashedFollowUps, code)) return false;
    const list = this.stashedFollowUps[code];
    if (!Array.isArray(list) || idx < 0 || idx >= list.length) return false;
    list.splice(idx, 1);
    if (!list.length) delete this.stashedFollowUps[code];
    cx.notify();
    return true;
  }

  /**
   * Follow-up on a closed card: POST /api/dump with parent_code (and attachments), undoable
   * for 6s. Text and attachments clear only after the server accepts it; credential holds keep
   * both in place, and Undo restores (or stashes) text + attachments cleanly.
   */
  submitFollowUp(item, cx) {
    const api = this.client();
    const rawText = this.followUpInput.value();
    const text = rawText.trim();
    const atts = item?.code && Object.prototype.hasOwnProperty.call(this.followUpAttachments, item.code)
      ? this.followUpAttachments[item.code]
      : null;
    const files = atts ? atts.payload() : [];
    const attSnap = atts ? atts.snapshot() : [];
    if (!api || !item?.code || atts?.busy || (!text && !files.length)) return;
    this.busyCode = item.code;
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        const res = await api.dump({
          text: text || `Attached ${files.map((f) => f.name).join(", ")}`,
          owner: item.owner || "",
          parentCode: item.code,
          attachments: files,
          delaySeconds: 6,
        });
        if (this.closed) return;
        this.busyCode = null;
        // HS267: credential-filter hold preserves the typed follow-up & attachments in place.
        if (res && res.status === "held") {
          this.error = HELD_DRAFT_MSG;
          cx.notify();
          return;
        }
        if (files.length) delete this.followUpAttachments[item.code];
        this.followUpCode = null;
        this.followUpInput.set_value("");
        this.restoreTriageFocus(this.followUpInput);
        writeLocalText(`steer:followup-draft:${item.code}`, "");
        this.showUndo(makeUndoEntry("dump", {
          codes: res?.undo_codes,
          undoToken: res?.undo_token,
          label: `Follow-up sent (${item.code})`,
          draft: { parentCode: item.code, text: rawText, attachments: attSnap },
        }), cx);
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.handleMutationError(err, "Follow-up failed.", cx);
      }
    });
  }

  /** Quick Dump dialog; `seed` ({ owner, prefill } from a routine tile) pre-fills the composer. */
  openDumpDialog(seed = null) {
    const act = seed ? normalizeTileAction({ kind: "steer", owner: seed.owner, prefill: seed.prefill }) : null;
    const props = act ? { role: "dump", owner: act.owner, prefill: act.prefill } : { role: "dump" };
    try {
      openOverlay({ mod: "steer", kind: "dialog", width: DUMP_DIALOG.width, height: DUMP_DIALOG.height, props });
    } catch {
      // Older Herdr builds without overlays.
    }
  }

  /**
   * Tap anything: open Quick Dump with a context ({ kind, id } from a Live tile, Needs you line, empty
   * slot, stuck message or the Card Detail `>_`). Only a ref that passes steer_core's registry opens;
   * the owner defaults to the System team (or the only workspace). Overlay props are plain strings.
   */
  openContextDump(rawRef, { owner = "", label = "", level = "ok", review = null } = {}) {
    const ref = cleanContextRef(rawRef);
    if (!ref || this.closed) return false;
    const to = String(owner || "") || this.promptTarget()?.owner || "";  // exact: never the workspace an id folds to
    const props = {
      role: "dump",
      context_kind: ref.kind,
      context_id: ref.id,
      context_label: String(label || "").slice(0, 120),
      context_level: ["ok", "warn", "crit"].includes(level) ? level : "ok",
      owner: to,
    };
    if (review && ref.kind === "card" && REVIEW_INTENTS.includes(review.intent)) {
      props.review_intent = review.intent;
      props.review_provider = String(review.provider || "");
    }
    try {
      openOverlay({ mod: "steer", kind: "dialog", width: DUMP_CONTEXT_DIALOG.width, height: DUMP_CONTEXT_DIALOG.height, props });
    } catch {
      return false;
    }
    return true;
  }

  /**
   * Refine… on a review's Undo bar: undo the tap first, then reopen the card's composer on the same intent
   * with Claude | Codex | Gemini | All 3. One in flight; inside the Refine dialog it just restores the note.
   */
  handleRefine(cx) {
    const entry = this.undoEntry;
    const api = this.client();
    if (!entry || entry.kind !== "decision" || !entry.review || !api || this.refineBusy) return;
    this.refineBusy = true;
    this.undoEntry = null;
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        await runUndo(api, entry);
        if (this.closed) return;
        this.poller?.announceChange();
        const dc = this.dumpComposer;
        if (this.role === "dump" && dc?.context?.review) {
          dc.text.state.set_value(entry.note || "");
        } else {
          this.refresh(cx);
          this.openContextDump({ kind: "card", id: entry.code }, {
            owner: entry.review.owner,
            label: `${entry.code} · ${intentMeta(entry.review.intent).word}`,
            review: entry.review,
          });
        }
      } catch (err) {
        if (!this.closed) this.error = err?.status === 409 ? "Already sent — too late to refine." : (err?.message || "Could not undo.");
      } finally {
        this.refineBusy = false;
        if (!this.closed) cx.notify();
      }
    });
  }

  /** A provider chip (or Ctrl/⌘+Enter) in the Refine… dialog: send the review to that family. */
  sendDumpReview(provider, cx) {
    const dc = this.dumpComposer;
    const api = this.client();
    if (!dc || !dc.context?.review || !api || dc.busy) return;
    cx.spawn(async (cx) => {
      const entry = await dc.sendReview(provider, api, this.workspaces);
      if (dc.authFailed) this.purgeMediaCache(this.config);
      if (this.closed) return;
      if (entry) this.showUndo(entry, cx);
      cx.notify();
    });
    cx.notify();
  }

  /** A starter chip in the Quick Dump dialog: "…" fills the input; a plain chip sends with 6s Undo. */
  runDumpStarter(i, cx) {
    const dc = this.dumpComposer;
    const api = this.client();
    if (!dc || !dc.context) return;
    cx.spawn(async (cx) => {
      const res = await dc.runStarter(i, api, this.workspaces);
      if (dc.authFailed) this.purgeMediaCache(this.config);
      if (this.closed) return;
      if (res && res.kind) this.showUndo(res, cx);
      cx.notify();
    });
    cx.notify();
  }

  /**
   * Retry / Dismiss one stuck message (or all of them). One POST per key: the per-id guard is held in
   * a Set and released the moment the POST settles, before the non-blocking /api/system refresh.
   * Dismiss offers the 6s Undo (undismiss with the server's token).
   */
  handleDeliveryAction(action, id, cx) {
    const one = action === "retry" || action === "dismiss";
    const key = one ? `${action}:${id}` : action;
    const api = this.client();
    const busy = this.system.deliveryBusy;
    if (!api || busy.has(key) || this.closed) return false;
    if (one && !/^[1-9][0-9]{0,15}$/.test(String(id))) return false;
    if (!one && action !== "retry-all" && action !== "dismiss-all") return false;
    busy.add(key);
    cx.notify();
    cx.spawn(async (cx) => {
      let res = null;
      let failure = null;
      try {
        res = await api.deliveryAction({ action, id });
      } catch (err) {
        failure = err || new Error("request failed");
      } finally {
        busy.delete(key);
      }
      if (this.closed) return;
      const s = this.system;
      const drop = (ids) => {
        const gone = new Set(ids.map(String));
        if (s.data && Array.isArray(s.data.held_deliveries)) {
          s.data.held_deliveries = s.data.held_deliveries.filter((r) => !gone.has(String(r?.id)));
        }
      };
      if (failure && failure.status === 404 && one) {
        drop([id]); // someone already handled it
      } else if (failure) {
        if (failure.isAuth) {
          this.handleMutationError(failure, "Could not update the message.", cx);
          return;
        }
        notify({ title: "Steer", body: failure.message || "Could not update the message.", level: "error", timeout: 3500 });
      } else if (action.startsWith("retry")) {
        drop(one ? [id] : stuckDeliveryRows(s.data).map((r) => r.id));
        const n = one ? 1 : Number(res?.count) || 0;
        notify({ title: "Steer", body: n === 1 ? "Retrying 1 message" : `Retrying ${n} messages`, level: "info", timeout: 2500 });
      } else {
        const ids = Array.isArray(res?.ids) ? res.ids : (one ? [Number(id)] : []);
        drop(ids);
        this.showUndo(makeUndoEntry("delivery", {
          ids,
          undoToken: res?.undo_token,
          label: ids.length === 1 ? "Message dismissed" : `${ids.length} messages dismissed`,
        }), cx);
      }
      if (!stuckDeliveryRows(s.data).length) s.openTiles.delete("needs:stuck-deliveries");
      cx.notify();
      this.loadSystem(cx);
    });
    return true;
  }

  closeDumpDialog() {
    if (this.overlayId === null || this.overlayId === undefined) return;
    try {
      closeOverlay(this.overlayId);
    } catch {
      // Already closed.
    }
  }

  submitDump(cx) {
    const dc = this.dumpComposer;
    const api = this.client();
    if (!dc || !api || dc.busy) return;
    cx.notify();
    cx.spawn(async (cx) => {
      const entry = await dc.submit(api, this.workspaces);
      if (dc.authFailed) this.purgeMediaCache(this.config);
      if (this.closed) return;
      if (entry) this.showUndo(entry, cx);
      cx.notify();
    });
  }

  voteBalanceUp(cardId, cx) {
    const api = this.client();
    pickBalanceCard(this, { advance: true });
    cx.notify();
    if (!api) return;
    cx.spawn(async () => {
      try {
        await api.voteBalance({ cardId, vote: "up" });
      } catch {
        // An upvote is a soft signal; never interrupt the calm empty state for it.
      }
    });
  }

  openDownvote(cardId, cx) {
    this.downvote = {
      cardId,
      reason: "",
      busy: false,
      error: "",
      noteInput: InputState.new({ value: "", placeholder: `Optional note (${DOWNVOTE_NOTE_MAX} chars)` }),
    };
    if (typeof this.downvote.noteInput.focus === "function") this.downvote.noteInput.focus();
    cx.notify();
  }

  closeDownvote(cx) {
    const input = this.downvote?.noteInput;
    this.downvote = null;
    this.restoreTriageFocus(input);
    input?.release?.();
    cx.notify();
  }

  /** Suppress the card immediately; roll back with a toast when the server refuses the vote. */
  submitDownvote(cx) {
    const dv = this.downvote;
    const api = this.client();
    if (!dv || dv.busy || !api) return;
    const note = dv.noteInput.value().trim().slice(0, DOWNVOTE_NOTE_MAX);
    const prevDeck = this.balanceDeck;
    const removed = (prevDeck.cards || []).find((c) => c.id === dv.cardId) || null;
    this.balanceDeck = { ...prevDeck, cards: (prevDeck.cards || []).filter((c) => c.id !== dv.cardId) };
    this.downvote = null;
    this.restoreTriageFocus(dv.noteInput);
    dv.noteInput?.release?.();
    pickBalanceCard(this, { advance: true });
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        await api.voteBalance({ cardId: dv.cardId, vote: "down", reason: dv.reason, note });
      } catch (err) {
        if (this.closed) return;
        if (removed && !(this.balanceDeck.cards || []).some((c) => c.id === removed.id)) {
          this.balanceDeck = { ...this.balanceDeck, cards: [...(this.balanceDeck.cards || []), removed] };
        }
        notify({ title: "Steer", body: err?.message || "Vote not saved.", level: "warn", timeout: 3500 });
        cx.notify();
      }
    });
  }

  handleAlertCloseout(item, cx) {
    const api = this.client();
    // A closeout is (workspace, code) or it is not sent. The code is read from the raw stored value by the one
    // rule (storedCardCode: no trimming, ASCII only), and the workspace is the card's or the alert's own,
    // exactly as given. A padded code or a missing workspace sends nothing, never a guess or the code alone.
    const code = storedCardCode(item?.code);
    const owner = item?.owner;
    if (!api || !code || typeof owner !== "string" || !owner) return;
    this.busyCode = item.code;
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        await api.requestAlertCloseout({ code, owner });
        if (this.closed) return;
        this.busyCode = null;
        notify({ title: "Steer", body: `Requested Sentry closeout for ${code}`, level: "info", timeout: 3000 });
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.busyCode = null;
        this.error = err?.message || "Closeout request failed.";
        cx.notify();
      }
    });
  }

  handleMutationError(err, fallback, cx) {
    if (err?.isAuth) {
      this.showSetup = true;
      this.setupError = err.message || "Authentication required.";
      this.purgeMediaCache(this.config);
    } else {
      this.error = err?.message || fallback;
    }
    cx.notify();
  }

  handleSaveSetup(cx) {
    const rawUrl = this.setupUrlInput.value().trim();
    const rawTok = this.setupTokenInput.value().trim();
    const uv = validateServerUrl(rawUrl);
    if (!uv.ok) {
      this.setupError = uv.error;
      cx.notify();
      return;
    }
    if (rawTok) {
      const tv = validateTokenValue(rawTok);
      if (!tv.ok) {
        this.setupError = tv.error;
        cx.notify();
        return;
      }
    }
    this.savingSetup = true;
    this.setupError = "";
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        let tokenToUse = rawTok;
        const prevUv = this.config?.url ? validateServerUrl(this.config.url) : null;
        const sameOrigin = Boolean(prevUv?.ok && prevUv.canonicalOrigin === uv.canonicalOrigin);
        if (!tokenToUse) {
          const existing = await resolveToken({
            url: uv.url,
            demo: false,
            token_file: sameOrigin ? (this.config?.token_file || "") : "",
            token_origin: sameOrigin ? (this.config?.token_origin || "") : "",
          });
          tokenToUse = existing.token || "";
          if (!tokenToUse) {
            if (this.closed) return;
            this.savingSetup = false;
            this.setupError = "Enter a bearer token for this server.";
            cx.notify();
            return;
          }
        }
        const probe = createClient({ url: uv.url, token: tokenToUse });
        const cfgResp = await probe.getConfig();
        if (this.closed) return;
        const isDemo = Boolean(cfgResp?.demo_mode) && uv.isLoopback;

        if (rawTok) {
          const savedTok = await saveToken(uv.url, rawTok);
          if (!savedTok.ok) {
            this.savingSetup = false;
            this.setupError = savedTok.error || "Could not store bearer token.";
            cx.notify();
            return;
          }
          this.tokenSource = savedTok.source;
        }
        const savedCfg = await saveConfig({
          url: uv.url,
          demo: isDemo,
          poll_ms: this.pollMs,
          token_file: (!rawTok && sameOrigin) ? (this.config?.token_file || "") : "",
          token_origin: (!rawTok && sameOrigin) ? (this.config?.token_origin || "") : "",
        });
        if (!savedCfg.ok) {
          this.savingSetup = false;
          this.setupError = savedCfg.error || "Could not save steer.json.";
          cx.notify();
          return;
        }
        // Switching servers wipes the previous origin's media cache (and the in-memory map).
        if (prevUv?.ok && !sameOrigin) this.purgeMediaCache(this.config);
        this.config = savedCfg.config;
        this.token = tokenToUse;
        this.setupTokenInput.set_value("");
        this.savingSetup = false;
        this.showSetup = false;
        this.error = "";
        this.startPolling(cx);
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.savingSetup = false;
        this.setupError = err?.message || "Connection test failed.";
        cx.notify();
      }
    });
  }

  handleConnectDemo(cx) {
    this.setupUrlInput.set_value(DEFAULT_DEMO_URL);
    this.setupTokenInput.set_value("");
    this.savingSetup = true;
    this.setupError = "";
    cx.notify();

    cx.spawn(async (cx) => {
      try {
        const probe = createClient({ url: DEFAULT_DEMO_URL, token: null });
        await probe.getConfig();
        if (this.closed) return;
        const saved = await saveConfig({ url: DEFAULT_DEMO_URL, demo: true, poll_ms: this.pollMs });
        if (!saved.ok) throw new Error(saved.error);
        const prevOrigin = mediaOrigin(this.config);
        if (prevOrigin && prevOrigin.hash !== mediaOrigin(saved.config)?.hash) this.purgeMediaCache(this.config);
        this.config = saved.config;
        this.token = null;
        this.tokenSource = "demo";
        this.savingSetup = false;
        this.showSetup = false;
        this.error = "";
        this.startPolling(cx);
        this.refresh(cx);
      } catch (err) {
        if (this.closed) return;
        this.savingSetup = false;
        this.setupError = err?.message || "Start Steer with `--demo` on http://127.0.0.1:8787 first.";
        cx.notify();
      }
    });
  }

  /** Wipe one origin's media cache on disk and forget the in-memory map. Fire-and-forget. */
  purgeMediaCache(config) {
    this.media?.forget();
    if (!config?.url || checking()) return;
    purgeOriginCache(config).catch(() => null);
  }

  /** Settings › Sign out: clear the origin-bound token and that origin's media cache. */
  handleSignOut(cx) {
    const cfg = this.config;
    if (!cfg?.url || this.savingSetup) return;
    this.savingSetup = true;
    cx.notify();
    cx.spawn(async (cx) => {
      try {
        await clearStoredToken(cfg.url);
      } catch {
        // Best effort; the token is also dropped from memory below.
      }
      this.purgeMediaCache(cfg);
      if (this.closed) return;
      this.token = null;
      this.tokenSource = "none";
      this.savingSetup = false;
      this.showSetup = true;
      this.setupError = "Signed out. The token and cached media for this server were removed.";
      cx.notify();
    });
  }

  /** A /media/ 401 already purged the origin cache in the helper: ask to reconnect. */
  handleMediaAuth(cx) {
    this.media?.forget();
    this.showSetup = true;
    this.setupError = "Authentication required to load attachments. Cached media for this server was cleared.";
    cx.notify();
  }

  /** Gallery thumb click: Lightbox at that attachment. */
  openLightboxAt(item, idx, cx) {
    openLightboxAtThumb(this, item, idx, cx);
    cx?.notify?.();
  }

  /** Space (triage): Lightbox for the target card when it has image attachments. */
  openLightboxFor(item, cx) {
    if (!item || !hasImageMedia(item)) return false;
    const full = this.detailItem?.code === item.code && this.detailItem.owner === item.owner ? this.detailItem : item;
    openLightboxForItem(this, full, 0, cx);
    return true;
  }

  openMediaInBrowser(url) {
    return openExternalUrl(url);
  }

  /** Standalone dock: its own badge model (this view's state), for the one job row. */
  dockBadge() {
    const items = Array.isArray(this.items) ? this.items : [];
    const urgent = items.filter((i) => i && (i.urgency === "urgent" || String(i.alert_meta?.severity || "").toLowerCase() === "urgent")).length;
    const data = this.system?.data;
    const scopes = data && typeof data === "object" ? scopeAlerts(data) : null;
    return {
      total: items.length,
      urgent,
      working: Array.isArray(this.waiting) ? this.waiting.length : 0,
      later: (Array.isArray(this.parkedActions) ? this.parkedActions.length : 0) + (Array.isArray(this.snoozed) ? this.snoozed.length : 0),
      sysLevel: this.sysLevel || "ok",
      levelLive: scopes ? scopes.levelLive : (this.sysLevel || "ok"),
      levelPlaybooks: scopes ? scopes.levelPlaybooks : "ok",
      offline: Boolean(this.error),
    };
  }

  /**
   * Standalone dock header (any layout, 360px): the same one row of jobs as the Steer layout's top
   * bar (`Deck · N | Agents · N | Machine ●`) plus Dump and You (where the gear was). No title row (the
   * dock tab already says Steer) and no second row of mini-tabs. Densest settings scroll rather than clip.
   */
  renderDockHeader(t) {
    const ts = typeScale();
    const segs = jobBarView(this.dockBadge(), { stage: "triage", job: this.currentJob() }).filter((m) => m.id !== "terminals");
    const width = Number(this.system.width) || 0;
    const you = youButtonView(this.dockBadge(), { stage: "triage", job: this.currentJob() });
    const youW = Math.max(DOCK_ICON_PX, 8 * 2 + Math.ceil(ts.sub * 0.6 * 3) + (you.countLabel ? 4 + Math.ceil(ts.pill * 0.6 * (2 + you.countLabel.length)) : 0));
    const room = width ? width - DOCK_PAD_PX * 2 - DOCK_ICON_PX - youW - DOCK_GAP_PX * 2 : Infinity;
    const fit = DOCK_DENSITIES.find((d) => jobBarWidth(segs, d, ts) <= room);
    const d = fit || DOCK_DENSITIES[DOCK_DENSITIES.length - 1];
    const amber = t.ansi3 || t.ansi11 || t.accent;
    const sc = semanticColors(t);
    const seg = (m) => {
      const fg = m.active ? t.foreground : t.muted;
      const dc = m.dot === "urgent" ? sc.alertUrgent : m.dot === "watch" ? amber : null;
      let lbl = div().text_size(ts.sub).font_semibold().text_color(fg).child(m.label);
      if (typeof lbl.whitespace_nowrap === "function") lbl = lbl.whitespace_nowrap();
      let el = h_flex()
        .id(`steer-dock-job-${m.id}`)
        .h(28)
        .px(d.segPx)
        .gap(4)
        .items_center()
        .rounded(6)
        .flex_none()
        .bg(m.active ? t.background : t.raised)
        .cursor_pointer()
        .hover((st) => st.bg(m.active ? t.background : (t.hover || t.selected || t.raised)))
        .on_click((_e, cx) => this.setMissionView(m.id, cx))
        .child(lbl);
      if (m.offline) el = el.child(div().text_size(ts.pill).font_semibold().text_color(sc.alertUrgent).child("Offline"));
      else if (m.countLabel && d.countText) {
        el = el.child(div().text_size(ts.pill).font_bold().text_color(fg).child(`· ${m.countLabel}`));
        if (dc) el = el.child(m.dot === "urgent" ? div().size(6).rounded(999).flex_none().bg(dc) : div().size(6).flex_none().bg(dc));
      } else if (m.countLabel || dc) el = el.child(m.dot === "urgent" ? div().size(6).rounded(999).flex_none().bg(dc) : div().size(6).flex_none().bg(dc || fg));
      return el;
    };
    let jobs = h_flex().id("steer-dock-jobs").p(2).gap(2).items_center().rounded(8).bg(t.raised).children(segs.map(seg));
    if (!fit) jobs = jobs.flex_1().min_w(0).overflow_x_scroll();
    else jobs = jobs.flex_none();
    return h_flex()
      .id("steer-dock-header")
      .w_full()
      .h(44)
      .px(DOCK_PAD_PX)
      .gap(DOCK_GAP_PX)
      .items_center()
      .border_b(1)
      .border_color(t.border)
      .bg(t.chrome || t.surface)
      .flex_none()
      .child(jobs)
      .when(Boolean(fit), (el) => el.child(div().flex_1()))
      .child(iconBtn(t, { id: "steer-dump-btn", icon: "dump-plus", color: t.foreground, onClick: () => this.openDumpDialog() }))
      .child(this.renderDockYou(t, ts, you));
  }

  /** The dock's You button (Later · History · Settings), where the gear was: its label never changes. */
  renderDockYou(t, ts, you) {
    const fg = you.active ? t.foreground : t.muted;
    let el = h_flex()
      .id("steer-you-btn")
      .h(28)
      .px(8)
      .gap(4)
      .items_center()
      .rounded(6)
      .flex_none()
      .bg(you.active ? t.background : t.raised)
      .cursor_pointer()
      .hover((st) => st.bg(you.active ? t.background : (t.hover || t.selected || t.raised)))
      .on_click((_e, cx) => {
        if (you.active && this.config?.url) {
          // A second click leaves You for the Deck (as the gear left Settings).
          this.setMissionView("deck", cx);
        } else {
          this.setMissionView("you", cx);
        }
      })
      .child(div().text_size(ts.sub).font_semibold().text_color(fg).child(you.label));
    if (you.countLabel) el = el.child(div().id("steer-you-count").text_size(ts.pill).font_bold().text_color(fg).child(`· ${you.countLabel}`));
    return el;
  }

  renderFilters(t) {
    const owners = [...new Set(this.items.map((i) => i.owner).filter(Boolean))];
    if (owners.length <= 1) return null;
    const keys = ["all", ...owners];
    return h_flex()
      .w_full()
      .px(12)
      .pt(8)
      .gap(4)
      .flex_wrap()
      .flex_none()
      .children(
        keys.map((key) => {
          const active = this.activeOwner === key;
          const count = key === "all" ? this.items.length : this.items.filter((i) => i.owner === key).length;
          const label = key === "all" ? `All · ${count}` : `${workspaceLabel(key, this.workspaces)} · ${count}`;
          return chip(t, {
            id: `steer-filter-${key}`,
            label,
            active,
            isSystem: isSystemOwner(key, this.workspaces),
            onClick: (_e, cx) => {
              this.activeOwner = key;
              cx.notify();
            },
          });
        }),
      );
  }

  /**
   * Universal 6s Undo (one slot shared by every undoable action): the PWA's inverted .toast, an ink
   * pill (r16) floating 12px in from the edges with canvas-ink text; Undo / Refine… are bold
   * canvas-ink text buttons on the pill.
   */
  renderUndoBar(t) {
    const ink = t.canvas || t.background;
    return h_flex()
      .id("steer-undo-wrap")
      .absolute()
      .bottom(12)
      .left(12)
      .right(12)
      .justify_center()
      .child(
        h_flex()
          .id("steer-undo-bar")
          .w_full()
          .max_w(440)
          .min_h(44)
          .pl(14)
          .pr(8)
          .py(6)
          .items_center()
          .justify_between()
          .gap(8)
          .rounded(16)
          .bg(t.foreground)
          .child(
            h_flex()
              .flex_1()
              .min_w(0)
              .gap(6)
              .items_center()
              .children([intentIconEl(this.undoEntry.glyph, ink, 13)].filter(Boolean))
              .child(div().min_w(0).text_size(typeScale().cardTitle).font_semibold().text_color(ink).truncate().child(this.undoEntry.label)),
          )
          .when(Boolean(this.undoEntry.review), (el) =>
            el.child(
              actionButton(t, {
                id: "steer-refine-btn",
                label: "Refine…",
                variant: "inverse",
                compact: true,
                disabled: Boolean(this.refineBusy),
                onClick: (_e, cx) => this.handleRefine(cx),
              }),
            ),
          )
          .child(
            actionButton(t, {
              id: "steer-undo-btn",
              label: "Undo",
              icon: "undo",
              variant: "inverse",
              compact: true,
              onClick: (_e, cx) => this.handleUndo(cx),
            }),
          ),
      );
  }

  /** role: "dump" — the Quick Dump dialog overlay. */
  renderDumpDialog(t, sc) {
    const root = v_flex()
      .id("steer-dump-root")
      .relative()
      .size_full()
      .min_h(0)
      .bg(t.surface)
      .text_color(t.foreground)
      .track_focus(this.focusHandle)
      .on_key_down((e, cx) => {
        if (isSubmitChord(e)) {
          this.submitDump(cx);
          if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
          return;
        }
        // Draft persistence + pasted-URL chips run here (an event handler), never in render().
        if (this.dumpComposer?.sync()) cx.notify();
      });
    const body = v_flex().flex_1().min_h(0).w_full().p(12);
    if (checking()) {
      body.child(div().text_size(typeScale().body).text_color(t.muted).child("Quick Dump"));
    } else if (this.showSetup) {
      body.child(div().text_size(typeScale().body).text_color(sc.alertUrgent).child("Connect Steer in the Steer panel first."));
    } else {
      body.child(renderDumpView(this, t));
    }
    root.child(body);
    if (this.undoEntry) root.child(this.renderUndoBar(t));
    return root;
  }

  /**
   * Render-time bookkeeping that must not act inside render(): the poller schedules a deferred
   * tick when this view comes on screen or another view announced a change, and a new
   * shared("steer.nav") signal for this role is applied from a deferred timer callback.
   */
  noteRenderSignals(cx) {
    if (checking() || this.role === "dump" || this.role === "lightbox") return;
    this.poller?.noteRender(cx);
    // When the Herdr window re-activates (Alt-Tab back), hand keyboard focus back to the
    // terminal from a deferred tick unless a Steer text field or modal dialog is open.
    const winActive = readWindowActive();
    if (winActive !== null) {
      const wasInactive = this.lastWindowActive === false;
      this.lastWindowActive = winActive;
      if (
        wasInactive
        && winActive
        && !this.windowRefocusScheduled
        && this.poller?.onScreen?.()
        && !this.isTextEntryOpen()
        && !steerModalOpen()
      ) {
        this.windowRefocusScheduled = true;
        cx.timer.after(1, () => {
          this.windowRefocusScheduled = false;
          if (this.closed || this.isTextEntryOpen() || steerModalOpen()) return;
          if (!this.poller?.onScreen?.()) return;
          if (readWindowActive() === false) return;
          this.focusTerminal();
        });
      }
    }
    const nav = readNav();
    if (this.navScheduled || !navIsFor(nav, { role: this.role, lastSeq: this.navSeq, now: Date.now() })) return;
    this.navSeq = nav.seq;
    this.navScheduled = true;
    cx.timer.after(1, (cx) => {
      this.navScheduled = false;
      if (!this.closed) this.applyNav(nav, cx);
    });
  }

  renderErrorBar(t, sc) {
    return h_flex()
      .w_full()
      .px(12)
      .py(8)
      .items_center()
      .justify_between()
      .gap(8)
      .bg(tint(sc.alertUrgent, "1c"))
      .border_b(1)
      .border_color(tint(sc.alertUrgent, "44"))
      .flex_none()
      .child(div().flex_1().min_w(0).text_size(typeScale().sub).text_color(sc.alertUrgent).truncate().child(this.error))
      .child(
        actionButton(t, {
          id: "steer-retry-btn",
          label: "Retry",
          variant: "danger",
          onClick: (_e, cx) => this.refresh(cx, { manual: true }),
        }),
      );
  }

  /** role: "mission" — Mission Control: no nav row (the top bar's job bar picks the view), just the view. */
  renderMission(t, sc) {
    let root = v_flex()
      .id("steer-mission-root")
      .relative()
      .size_full()
      .min_h(0)
      .bg(t.surface)
      .text_color(t.foreground)
      .track_focus(this.focusHandle)
      .on_key_down((e, cx) => {
        if (handleTriageKey(this, e, cx) && cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
      });
    if (typeof root.on_size_change === "function") {
      root = root.on_size_change((size, cx) => {
        const w = logicalPx(size?.width);
        if (w > 0 && w !== this.missionWidth) {
          this.missionWidth = w;
          cx.notify();
        }
      });
    }
    if (this.error && !this.showSetup) root.child(this.renderErrorBar(t, sc));
    if (checking()) {
      const ts = typeScale();
      root.child(
        v_flex()
          .p(16)
          .gap(4)
          .child(div().text_size(ts.heading).font_semibold().text_color(t.foreground).child("Steer Mission Control"))
          .child(div().text_size(ts.body).text_color(t.muted).child("Ready to connect.")),
      );
    } else if (this.showSetup && !(this.missionView === "you" && this.activity.segment === "settings")) {
      root.child(v_flex().flex_1().min_h(0).p(16).overflow_y_scrollbar().child(renderSetupView(this, t)));
    } else {
      root.child(renderMissionBody(this, t, sc));
    }
    if (this.undoEntry) root.child(this.renderUndoBar(t));
    return root;
  }

  render(cx) {
    this.noteRenderSignals(cx);

    const t = theme();
    const sc = semanticColors(t);
    if (this.role === "lightbox") return renderLightbox(this, t);
    if (this.role === "dump") return this.renderDumpDialog(t, sc);
    if (this.role === "mission") return this.renderMission(t, sc);
    const visibleItems = this.visibleItems();

    let root = v_flex()
      .id("steer-root")
      .relative()
      .size_full()
      .min_h(0)
      .bg(t.surface)
      .text_color(t.foreground)
      .track_focus(this.focusHandle)
      .on_key_down((e, cx) => {
        if (handleTriageKey(this, e, cx) && cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
      });
    if (typeof root.on_size_change === "function") {
      // Drawer / dock width (layout px) picks 1 or 2 System tile columns; handlers only, never render().
      root = root.on_size_change((size, cx) => {
        const w = logicalPx(size?.width);
        if (w > 0 && w !== this.system.width) {
          this.system.width = w;
          cx.notify();
        }
      });
    }
    // Bare (inside the Steer layout): zero chrome of its own. Standalone: one job row.
    if (!this.bare) root = root.child(this.renderDockHeader(t));

    if (this.error && !this.showSetup) root.child(this.renderErrorBar(t, sc));

    if (!this.showSetup && !this.detailCode && this.drawerTab === "deck") {
      const filters = this.renderFilters(t);
      if (filters) root.child(filters);
    }

    const scrollBody = v_flex()
      .id("steer-scroll")
      .flex_1()
      .min_h(0)
      .w_full()
      .p(12)
      .gap(12)
      .overflow_y_scrollbar()
      .track_scroll(this.scrollHandle);

    if (checking()) {
      const ts = typeScale();
      scrollBody.child(
        v_flex()
          .p(16)
          .gap(4)
          .rounded(10)
          .bg(t.background)
          .border_1()
          .border_color(t.border)
          .child(div().text_size(ts.heading).font_semibold().text_color(t.foreground).child("Steer Decision Deck"))
          .child(div().text_size(ts.body).text_color(t.muted).child("Ready to connect.")),
      );
    } else if (this.showSetup) {
      scrollBody.child(renderSetupView(this, t));
    } else if (!this.detailCode && (this.drawerTab === "agents" || this.drawerTab === "you")) {
      root.child(renderActivityView(this, t, { layout: "stack", door: this.drawerTab }));
      if (this.undoEntry) root.child(this.renderUndoBar(t));
      return root;
    } else if (!this.detailCode && this.drawerTab === "machine") {
      // One job at a time, picked by the job bar / job row; no bottom bar.
      scrollBody.child(renderSystemSegment(this, t, { surface: "drawer" }));
    } else if (this.detailCode && this.detailItem) {
      // Detail owns its scrolling body and pins its CTA bar at the bottom of the drawer.
      const isParked = Boolean(
        this.detailItem.parked || this.parkedActions.some((p) => p.code === this.detailCode && p.owner === this.detailItem.owner),
      );
      root.child(
        div().id("steer-detail-slot").flex_1().min_h(0).w_full().child(
          renderDetailView(this, t, this.detailItem, {
            workspaces: this.workspaces,
            isParked,
            pad: 12,
          }),
        ),
      );
      if (this.undoEntry) root.child(this.renderUndoBar(t));
      return root;
    } else {
      if (!this.hasLoadedOnce && this.loading && !visibleItems.length) {
        scrollBody.child(
          v_flex()
            .id("steer-skeleton")
            .w_full()
            .gap(8)
            .children(
              [0, 1, 2].map((i) =>
                v_flex()
                  .id(`drawer-skeleton-${i}`)
                  .w_full()
                  .p(12)
                  .gap(8)
                  .rounded(10)
                  .bg(t.background)
                  .border_1()
                  .border_color(t.border)
                  .child(div().w(64).h(12).rounded(4).bg(t.raised))
                  .child(div().w_full().h(14).rounded(4).bg(t.raised))
                  .child(div().w(160).h(10).rounded(4).bg(t.raised)),
              ),
            ),
        );
      } else if (visibleItems.length) {
        scrollBody.children(
          visibleItems.map((item, idx) =>
            renderCard(this, t, item, { workspaces: this.workspaces, isParked: false, selected: idx === this.selectedIdx }),
          ),
        );
      } else if (this.activeOwner === "all") {
        scrollBody.child(this.renderEmptyState(t));
      } else {
        const ts = typeScale();
        scrollBody.child(
          v_flex()
            .p(16)
            .gap(4)
            .items_center()
            .rounded(10)
            .bg(t.background)
            .border_1()
            .border_color(t.border)
            .child(div().text_size(ts.heading).font_semibold().text_color(t.foreground).child("All clear"))
            .child(div().text_size(ts.body).text_color(t.muted).child("No open decisions, actions, or alerts right now.")),
        );
      }

      const shelves = renderShelves(this, t, {
        parkedActions: this.parkedActions,
        waiting: this.waiting,
        snoozed: this.snoozed,
        workspaces: this.workspaces,
      });
      if (shelves) scrollBody.child(shelves);
    }

    root.child(scrollBody);
    if (this.undoEntry) root.child(this.renderUndoBar(t));
    return root;
  }
}
