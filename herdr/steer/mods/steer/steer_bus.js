// Steer cross-mod bus for Herdr Desktop: pure, dependency-free ES module mirrored byte-for-byte into
// mods/steer/ and mods/steer-tabs/. Zero DOM, zero GPUI, zero herdr imports.
//
// Every value that crosses Herdr's shared() store is rebuilt here from strict allowlists:
// bounded counts, slug-shaped keys, card codes (^[A-Z]{1,4}[0-9]{1,6}$), enum states, and
// timestamps. Tokens, server URLs, subjects and card bodies can never pass through.

export const BADGE_KEY = "steer.badge";
export const POLLER_KEY = "steer.poller";
export const NAV_KEY = "steer.nav";
export const MODAL_KEY = "steer.modal";

export const CODE_RE = /^[A-Z]{1,4}[0-9]{1,6}$/;
export const SLUG_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/;
export const FORBIDDEN_KEYS = new Set(["__proto__", "constructor", "prototype"]);
export const SYS_LEVELS = new Set(["ok", "warn", "crit"]);
export const PULSE_STATES = new Set(["waiting", "moving", "spinning", "stalled", "quota", "down", "clear"]);
export const STEER_ROLES = new Set(["drawer", "mission"]);
export const NAV_ACTIONS = new Set(["open_card", "open_workspace", "open_view"]);
// Two doors: deck / actions / agents / machine / you are the views (actions = the Deck's Actions chip;
// "you:history" / "you:settings" open You on that section). Every older name stays an accepted alias for
// older senders and keys (jobForView): activity / fleet / system → Agents, live / playbooks → Machine,
// later / history / settings → You. "system" no longer lands smartly: Fleet always opens on Agents.
export const NAV_VIEWS = new Set([
  "deck", "actions", "agents", "machine", "you", "you:later", "you:history", "you:settings",
  "activity", "live", "playbooks", "fleet", "system", "settings", "later", "history",
]);
export const PANEL_CHILDREN = Object.freeze(["files", "changes", "steer-drawer"]);
// The one job bar in the Steer layout's top bar: Terminals | Deck | Agents | Machine, then the You
// button where the gear was. "terminals" is the Coding Mode stage; every other job opens Mission Control.
export const STEER_JOBS = Object.freeze(["deck", "agents", "machine"]);
export const JOB_SEGMENTS = Object.freeze(["terminals", ...STEER_JOBS]);
// The view a Steer surface shows, as published in the badge (`view` + `viewRole`): a job or You.
export const BADGE_VIEWS = new Set([...STEER_JOBS, "you"]);
// The two stages of the Steer layout. They are not a stack: Terminals is the always-mounted
// `terminals` row (`main` = { "tab": "active" } + the drawer panel); Mission Control ("triage")
// is the `triage-steer` block shown beside it, so the live active tab stays on screen in Deck.
export const STAGE_CHILDREN = Object.freeze(["terminals", "triage"]);
export const MISSION_BLOCK_ID = "triage-steer";
export const TERMINALS_BLOCK_ID = "terminals";
export const COLLAPSED_SIDEBAR_PX = 160;
export const NAV_MAX_AGE_MS = 60000;
// Steer dialogs that take the keyboard: while one is open, Drawer / Mission ignore `steer.*` keys.
export const MODAL_ROLES = new Set(["dump", "lightbox"]);
export const MODAL_TTL_MS = 60000;
export const MODAL_REFRESH_MS = 20000;
// Largest clock skew tolerated for a timestamp in the future (lease expiry beyond its TTL, nav `at`).
export const MAX_FUTURE_SKEW_MS = 5000;

function own(obj, key) {
  return obj && typeof obj === "object" && Object.prototype.hasOwnProperty.call(obj, key) ? obj[key] : undefined;
}

function count(raw) {
  const n = Number(raw);
  return Number.isFinite(n) && n > 0 ? Math.min(Math.floor(n), 1000000) : 0;
}

/** Lowercase slug key, or "" for anything else (including prototype names). */
export function slugKey(raw) {
  const key = String(raw ?? "").trim().toLowerCase();
  return SLUG_RE.test(key) && !FORBIDDEN_KEYS.has(key) ? key : "";
}

export function cardCode(raw) {
  return typeof raw === "string" && CODE_RE.test(raw) ? raw : null;
}

function safeSeq(raw) {
  const n = Number(raw);
  return Number.isInteger(n) && n > 0 && n < 1e12 ? n : 0;
}

function safeTime(raw) {
  const n = Number(raw);
  return Number.isFinite(n) && n > 0 && n < 1e14 ? Math.floor(n) : 0;
}

/**
 * Reader-side validation of shared("steer.badge"). Same allowlists as the publisher's
 * steer_core.sanitizeSteerBadge, rebuilt into null-prototype maps.
 */
export function readSteerBadge(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  const byOwner = Object.create(null);
  const srcOwners = own(src, "byOwner");
  for (const k of srcOwners && typeof srcOwners === "object" ? Object.keys(srcOwners) : []) {
    const key = slugKey(k);
    const o = own(srcOwners, k);
    if (!key || !o || typeof o !== "object") continue;
    const st = String(own(o, "pulseState") ?? "").toLowerCase();
    byOwner[key] = {
      open: count(own(o, "open")),
      urgent: count(own(o, "urgent")),
      actions: count(own(o, "actions")),
      pulseState: PULSE_STATES.has(st) ? st : "clear",
    };
  }
  const byAgent = Object.create(null);
  const srcAgents = own(src, "byAgent");
  for (const k of srcAgents && typeof srcAgents === "object" ? Object.keys(srcAgents) : []) {
    const key = slugKey(k);
    const a = own(srcAgents, k);
    if (!key || !a || typeof a !== "object") continue;
    byAgent[key] = { count: count(own(a, "count")), urgent: count(own(a, "urgent")), topCode: cardCode(own(a, "topCode")) };
  }
  const sys = SYS_LEVELS.has(own(src, "sysLevel")) ? own(src, "sysLevel") : "ok";
  const live = own(src, "levelLive");
  const playbooks = own(src, "levelPlaybooks");
  // An older publisher's view name (activity, live, playbooks, settings) reads as the job it now lives in.
  const view = jobForView(own(src, "view"));
  const viewRole = own(src, "viewRole");
  const viewOk = BADGE_VIEWS.has(view) && STEER_ROLES.has(viewRole);
  return {
    total: count(own(src, "total")),
    urgent: count(own(src, "urgent")),
    actions: count(own(src, "actions")),
    working: count(own(src, "working")),
    later: count(own(src, "later")),
    sysLevel: sys,
    // An older publisher without per-job levels: its one System level stands for Live.
    levelLive: SYS_LEVELS.has(live) ? live : sys,
    levelPlaybooks: SYS_LEVELS.has(playbooks) ? playbooks : "ok",
    view: viewOk ? view : "",
    viewRole: viewOk ? viewRole : "",
    offline: own(src, "offline") === true,
    byOwner,
    byAgent,
  };
}

// ---- Single-poller lease: shared("steer.poller") = { holder, role, until, seq }.

const HOLDER_RE = /^[a-z0-9]{6,24}$/;

export function sanitizeLease(raw) {
  const holder = String(own(raw, "holder") ?? "");
  const role = String(own(raw, "role") ?? "");
  return {
    holder: HOLDER_RE.test(holder) ? holder : "",
    role: STEER_ROLES.has(role) ? role : "",
    until: safeTime(own(raw, "until")),
    seq: safeSeq(own(raw, "seq")),
  };
}

/** A fresh opaque instance id for one Steer view (never derived from anything secret). */
export function newHolderId(rand = Math.random) {
  let out = "";
  while (out.length < 12) {
    const r = Number(rand());
    out += Math.floor((Number.isFinite(r) ? Math.abs(r) % 1 : 0) * 36).toString(36);
  }
  return out.slice(0, 12);
}

/**
 * Decide whether one Steer view polls on this tick.
 * - Hidden views (window hidden, or block not on screen) never poll.
 * - A visible view polls when it holds the lease, the lease expired, or the holder's role is
 *   no longer on screen (a stack switched): it then claims (or renews) the lease.
 * Returns { poll, claim, lease } where lease is what to publish when claim is true.
 */
export function leaseDecision({ lease, selfId, role, visible, roleVisible = null, now, ttlMs, seq = 0 }) {
  const cur = sanitizeLease(lease);
  const next = { holder: selfId, role, until: Math.floor(now + ttlMs), seq: Math.max(cur.seq, safeSeq(seq)) };
  if (!visible || !HOLDER_RE.test(String(selfId || "")) || !STEER_ROLES.has(role)) return { poll: false, claim: false, lease: cur };
  const mine = cur.holder === selfId;
  // A lease that ends further out than one TTL (+ skew) was written by a bad clock, a persisted
  // stale state or a hostile writer: treat it as expired so it can never suppress refresh.
  const farFuture = cur.until > now + ttlMs + MAX_FUTURE_SKEW_MS;
  const expired = !cur.holder || cur.until <= 0 || cur.until <= now || farFuture;
  const holderHidden = !mine && cur.role && typeof roleVisible === "function" && roleVisible(cur.role) === false;
  if (mine || expired || holderHidden) {
    // Renew only when half the TTL is spent, so shared() is written rarely.
    const claim = !mine || cur.until - now < ttlMs / 2 || next.seq !== cur.seq;
    return { poll: true, claim, lease: next };
  }
  return { poll: false, claim: false, lease: cur };
}

/** Bump the lease's state sequence after a mutation or fresh state so the other view resyncs. */
export function bumpLeaseSeq(lease) {
  const cur = sanitizeLease(lease);
  return { ...cur, seq: cur.seq + 1 };
}

// ---- Modal lease: shared("steer.modal") = { holder, role, until } while Quick Dump or the
// Lightbox is open. Herdr delivers `<mod>.<command>` to every shown copy of a mod, so the deck
// behind a Steer dialog would otherwise also run Esc / letter keys meant for the dialog.

export function sanitizeModal(raw) {
  const holder = String(own(raw, "holder") ?? "");
  const role = String(own(raw, "role") ?? "");
  const ok = HOLDER_RE.test(holder) && MODAL_ROLES.has(role);
  return { holder: ok ? holder : "", role: ok ? role : "", until: ok ? safeTime(own(raw, "until")) : 0 };
}

/** The lease a modal publishes (on open, then every MODAL_REFRESH_MS); null for any other role. */
export function makeModalLease(selfId, role, now, ttlMs = MODAL_TTL_MS) {
  const ttl = Math.min(Math.max(Number(ttlMs) || 0, 1000), MODAL_TTL_MS);
  const lease = sanitizeModal({ holder: selfId, role, until: Math.floor(Number(now) + ttl) });
  return lease.holder && lease.until ? lease : null;
}

/** True while a valid, unexpired modal lease exists (a lease beyond TTL + skew is ignored). */
export function modalActive(raw, now) {
  const m = sanitizeModal(raw);
  if (!m.holder || !Number.isFinite(now)) return false;
  return m.until > now && m.until <= now + MODAL_TTL_MS + MAX_FUTURE_SKEW_MS;
}

/** True when the published lease belongs to this modal (so close() may clear it). */
export function modalHeldBy(raw, selfId) {
  const m = sanitizeModal(raw);
  return Boolean(m.holder) && m.holder === String(selfId || "");
}

// ---- Navigation signal: shared("steer.nav") = { action, owner, code, view, target, seq, at }.

export function sanitizeNav(raw) {
  const action = String(own(raw, "action") ?? "");
  const view = String(own(raw, "view") ?? "");
  const target = String(own(raw, "target") ?? "");
  return {
    action: NAV_ACTIONS.has(action) ? action : "",
    owner: slugKey(own(raw, "owner")),
    code: cardCode(own(raw, "code")) || "",
    view: NAV_VIEWS.has(view) ? view : "",
    target: STEER_ROLES.has(target) ? target : "",
    seq: safeSeq(own(raw, "seq")),
    at: safeTime(own(raw, "at")),
  };
}

/** Next nav signal; returns null when the request is not a valid allowlisted action. */
export function makeNav(prev, { action, owner = "", code = "", view = "", target = "" }, now) {
  const nav = sanitizeNav({ action, owner, code, view, target, seq: sanitizeNav(prev).seq + 1, at: now });
  if (!nav.action) return null;
  if (nav.action === "open_card" && !nav.code) return null;
  if (nav.action === "open_workspace" && !nav.owner) return null;
  if (nav.action === "open_view" && !nav.view) return null;
  return nav;
}

/** True when a nav signal is new for this view, addressed to its role, and still fresh. */
export function navIsFor(nav, { role, lastSeq, now }) {
  const n = sanitizeNav(nav);
  if (!n.action || !n.seq || n.seq <= safeSeq(lastSeq)) return false;
  if (n.target && n.target !== role) return false;
  // Reject missing, stale (older than NAV_MAX_AGE_MS) and future (beyond MAX_FUTURE_SKEW_MS) signals.
  if (!Number.isFinite(now) || n.at <= 0) return false;
  if (n.at > now + MAX_FUTURE_SKEW_MS) return false;
  return now - n.at <= NAV_MAX_AGE_MS;
}

// ---- Layout tree helpers (layout() as written with clicks).

export function findLayoutNode(tree, id) {
  if (!tree || typeof tree !== "object") return null;
  const stack = [tree];
  let guard = 0;
  while (stack.length && guard < 2000) {
    guard += 1;
    const node = stack.pop();
    if (!node || typeof node !== "object") continue;
    if (own(node, "id") === id) return node;
    const kids = own(node, "children");
    if (Array.isArray(kids)) for (const k of kids) stack.push(k);
    const root = own(node, "root");
    if (root && typeof root === "object") stack.push(root);
  }
  return null;
}

/** The active child id of a stack node, or "" when the layout has no such stack. */
export function stackActive(tree, id) {
  const node = findLayoutNode(tree, id);
  if (!node) return "";
  const active = own(node, "active");
  if (typeof active === "string" && active) return active;
  const kids = own(node, "children");
  const first = Array.isArray(kids) ? kids.find((k) => k && typeof k.id === "string") : null;
  return first ? first.id : "";
}

export function nodeHidden(tree, id) {
  const node = findLayoutNode(tree, id);
  return Boolean(node && own(node, "hidden") === true);
}

/** The Steer layout: the Mission block beside the always-mounted active-tab block `main`. */
export function isSteerLayout(tree) {
  return Boolean(findLayoutNode(tree, MISSION_BLOCK_ID) && findLayoutNode(tree, "main"));
}

/**
 * The shown stage: "triage" while the Mission block is shown, else "terminals"; "" outside the
 * Steer layout. The active tab (`main`) is mounted in both stages.
 */
export function stageOf(tree) {
  if (!isSteerLayout(tree)) return "";
  return nodeHidden(tree, MISSION_BLOCK_ID) ? "terminals" : "triage";
}

/** The stage a planned command list switches to ("triage" | "terminals"), or "" when it switches none. */
export function stageTargetOf(cmds) {
  for (const c of Array.isArray(cmds) ? cmds : []) {
    if (!Array.isArray(c) || own(c[1], "id") !== MISSION_BLOCK_ID) continue;
    if (c[0] === "layout.show") return "triage";
    if (c[0] === "layout.hide") return "terminals";
  }
  return "";
}

/**
 * Is a Steer view of this role on screen? Outside the Steer layout (standalone mod, a pane
 * or a window) Herdr gives no stack to inspect, so the view counts as visible and the
 * lease alone keeps polling single. Inside it, the stage and panel stacks decide.
 */
export function roleVisible(tree, role) {
  if (!STEER_ROLES.has(role)) return false;
  if (!isSteerLayout(tree)) return true;
  const stage = stageOf(tree);
  if (role === "mission") return stage === "triage";
  if (role === "drawer") return stage === "terminals" && !nodeHidden(tree, "panel") && stackActive(tree, "panel-body") === "steer-drawer";
  return false;
}

/** The panel strip selection: "" when the right panel is hidden. */
export function panelSelection(tree) {
  if (!findLayoutNode(tree, "panel") || nodeHidden(tree, "panel")) return "";
  const active = stackActive(tree, "panel-body");
  return PANEL_CHILDREN.includes(active) ? active : "";
}

/** Sidebar is in icon-only rail mode under 160px (folded rail is 44px; 76px on macOS). */
export function isCollapsedWidth(width) {
  const w = Number(width);
  return Number.isFinite(w) && w > 0 && w < COLLAPSED_SIDEBAR_PX;
}

export function sidebarWidth(tree) {
  const node = findLayoutNode(tree, "sidebar");
  const px = Number(own(own(node, "size"), "px"));
  return Number.isFinite(px) ? px : 0;
}

// ---- View models for the top bar and sidebar badges.

/**
 * The workspace a Herdr space belongs to, by its typed name. The answer never depends on roster order:
 *   1. a workspace whose configured id is the name wins, wherever it sits in the roster: another workspace's
 *      label or alias never shadows an id;
 *   2. otherwise a label or alias counts only when it names exactly one workspace. A name two workspaces claim
 *      names neither ("": no badge, no Jump);
 *   3. a name no workspace claims is its own key (the badge of a space outside the config).
 * Steps 1 and 2 read every configured id exactly as configured, before any badge-map sanitising: `constructor`
 * and `prototype` are valid workspace ids, and dropping them here would hand their spaces to whoever lists the
 * word as an alias. The answer is therefore a workspace id, not a sanitised map key: compare it, or key a Map
 * with it, never a plain object.
 */
export function ownerKeyForSpace(space, workspaces = []) {
  const name = String(own(space, "name") ?? "").trim().toLowerCase();
  if (!name) return "";
  const roster = new Map();
  for (const w of Array.isArray(workspaces) ? workspaces : []) {
    const id = own(w, "id");
    if (typeof id === "string" && id && !roster.has(id)) roster.set(id, w);
  }
  if (roster.has(name)) return name;
  const claimed = new Map();
  for (const [id, w] of roster) {
    const label = String(own(w, "label") ?? "").trim().toLowerCase();
    const aliases = Array.isArray(own(w, "aliases")) ? own(w, "aliases").map((a) => String(a || "").toLowerCase()) : [];
    if (name === label || aliases.includes(name)) claimed.set(id, w);
  }
  if (claimed.size) return claimed.size === 1 ? claimed.keys().next().value : "";
  return slugKey(name);
}

/**
 * Space row Steer pill. Expanded: right-aligned numeric pill. Collapsed rail: corner dot
 * (urgent / action) or tiny count, never text that could truncate.
 * Returns null when the workspace has nothing open.
 */
export function spaceBadgeView(badge, ownerKey, { collapsed = false } = {}) {
  const b = readSteerBadge(badge);
  const key = slugKey(ownerKey);
  const row = key ? own(b.byOwner, key) : undefined;
  if (!row || !row.open) return null;
  const tone = row.urgent ? "urgent" : row.actions ? "action" : "neutral";
  const label = row.open > 99 ? "99+" : String(row.open);
  return collapsed
    ? { mode: "dot", tone, label: row.open > 9 ? "9+" : label, count: row.open, owner: key }
    : { mode: "pill", tone, label, count: row.open, owner: key };
}

/** Badge keys an agent can match: its tab name, title and name, slugged. */
export function agentBadgeKeys(agent) {
  const keys = [];
  for (const k of ["tab_name", "title", "name", "label", "pane_name"]) {
    const key = slugKey(own(agent, k));
    if (key && !keys.includes(key)) keys.push(key);
  }
  return keys;
}

/** Agent row card-count indicator, or null when the agent has no open card. */
export function agentBadgeView(badge, agent, { collapsed = false } = {}) {
  const b = readSteerBadge(badge);
  for (const key of agentBadgeKeys(agent)) {
    const row = own(b.byAgent, key);
    if (row && row.count) {
      return {
        mode: collapsed ? "dot" : "pill",
        tone: row.urgent ? "urgent" : "action",
        label: row.count > 9 ? "9+" : String(row.count),
        count: row.count,
        topCode: row.topCode,
        key,
      };
    }
  }
  return null;
}

const AGENTS_VIEWS = new Set(["agents", "activity", "fleet", "system"]);
const MACHINE_VIEWS = new Set(["machine", "live", "playbooks"]);
const YOU_VIEWS = new Set(["you", "you:later", "you:history", "you:settings", "later", "history", "settings"]);

/**
 * The job a nav view name lands on: "deck" (actions is a Deck filter), "agents", "machine", "you", or "".
 * Older names keep working: activity / fleet / system → agents, live / playbooks → machine, settings → you.
 */
export function jobForView(view) {
  const v = String(view ?? "");
  if (v === "deck" || v === "actions") return "deck";
  if (AGENTS_VIEWS.has(v)) return "agents";
  if (MACHINE_VIEWS.has(v)) return "machine";
  if (YOU_VIEWS.has(v)) return "you";
  return "";
}

/** The section of You a nav view names: "later" | "history" | "settings" | "" (You's own default). */
export function youSectionForView(view) {
  const v = String(view ?? "");
  const sec = v.startsWith("you:") ? v.slice(4) : v;
  return sec === "later" || sec === "history" || sec === "settings" ? sec : "";
}

function countLabel(n) {
  return n > 99 ? "99+" : String(n);
}

function levelDot(level) {
  return level === "crit" ? "urgent" : level === "warn" ? "watch" : "";
}

/**
 * The one job bar: `Terminals | Deck · N | Agents · N | Machine ●`.
 * - stage "triage" fills the Mission job (`job`), else Terminals is filled.
 * - `docked` (the Deck drawer is shown beside the terminals) underlines the drawer's job.
 * - Deck counts open cards (red dot while urgent; "Offline" while the badge says offline);
 *   Agents counts requests in flight; Machine carries the louder of Live's and Playbooks' dots.
 * You is not a segment: it is the button where the gear was (youButtonView).
 * Returns [{ id, label, count, countLabel, dot: "" | "watch" | "urgent", offline, active, underline }].
 */
export function jobBarView(badge, { stage = "", job = "", docked = false, dockJob = "" } = {}) {
  const b = readSteerBadge(badge);
  const inMission = stage === "triage";
  const viewJob = jobForView(job);
  // You (the button beside the bar) fills no job segment.
  const missionJob = STEER_JOBS.includes(viewJob) ? viewJob : (viewJob === "you" ? "" : "deck");
  const dockView = jobForView(dockJob);
  const drawerJob = STEER_JOBS.includes(dockView) ? dockView : (missionJob || "deck");
  const machineLevel = b.levelLive === "crit" || b.levelPlaybooks === "crit" ? "crit"
    : (b.levelLive === "warn" || b.levelPlaybooks === "warn" ? "warn" : "ok");
  const seg = (id, label, extra = {}) => ({
    id,
    label,
    count: 0,
    countLabel: "",
    dot: "",
    offline: false,
    active: id === "terminals" ? !inMission : inMission && id === missionJob,
    underline: !inMission && docked && id === drawerJob,
    ...extra,
  });
  return [
    seg("terminals", "Terminals"),
    seg("deck", "Deck", {
      count: b.total,
      countLabel: b.total ? countLabel(b.total) : "",
      dot: b.urgent > 0 ? "urgent" : "",
      offline: b.offline,
    }),
    seg("agents", "Agents", { count: b.working, countLabel: b.working ? countLabel(b.working) : "" }),
    seg("machine", "Machine", { dot: levelDot(machineLevel) }),
  ];
}

/**
 * The You button, where the gear was: `You · N` (Later: saved actions + snoozed). Its label never changes;
 * it is filled while Mission Control shows You. Returns { id, label, count, countLabel, active }.
 */
export function youButtonView(badge, { stage = "", job = "" } = {}) {
  const b = readSteerBadge(badge);
  return {
    id: "you",
    label: "You",
    count: b.later,
    countLabel: b.later ? countLabel(b.later) : "",
    active: stage === "triage" && jobForView(job) === "you",
  };
}

/**
 * Top bar density ladder, richest first (GPUI gives JS no text metrics, so the bar budgets with the
 * same box model it renders):
 *   L0 full · L1 Dump sheds its label (a + icon) · L2 tighter segments · L3 counts (and Offline)
 *   become 6px dots · L4 the cluster gaps tighten.
 * Every job label stays whole at every level, Terminals included: the `>_` glyph is the System
 * team's mark, so the Terminals job never borrows it. A 1024px window at a 20px font fits L4.
 * The bar carries no Files | Changes buttons: the right panel only hosts the docked drawer.
 */
export const BAR_DENSITIES = Object.freeze([
  Object.freeze({ level: 0, segPx: 12, gap: 8, countText: true, iconDump: false }),
  Object.freeze({ level: 1, segPx: 12, gap: 8, countText: true, iconDump: true }),
  Object.freeze({ level: 2, segPx: 8, gap: 8, countText: true, iconDump: true }),
  Object.freeze({ level: 3, segPx: 6, gap: 8, countText: false, iconDump: true }),
  Object.freeze({ level: 4, segPx: 2, gap: 2, countText: false, iconDump: true }),
]);
export const BAR_GLYPH_EM = 0.6;
export const BAR_SEG_H = 28;
export const BAR_ICON_PX = 28;
export const BAR_GAP = 8;
export const BAR_PAD = 8;
export const BAR_SEG_GAP = 2;
// A hairline gap after Deck: the PWA's Fleet grouping (Agents · Machine).
export const BAR_GROUP_GAP = 6;
export const BAR_DOT_PX = 6;
// Gap between the left cluster (sidebar button, space tabs, +) and the right cluster.
export const BAR_CLUSTER_GAP = 12;

/** What the left cluster keeps before the space tabs scroll: the + button, and the sidebar button when shown. */
export function barLeftMin({ sidebarButton = false } = {}) {
  return BAR_ICON_PX + (sidebarButton ? BAR_ICON_PX + 4 : 0);
}

export function estimateBarText(text, size) {
  return Math.ceil(String(text ?? "").length * Number(size || 0) * BAR_GLYPH_EM);
}

/** Width (px) of one job segment at a density: padding, label, count text or dot, offline mark. */
export function jobSegmentWidth(seg, density, ts) {
  const sub = Number(ts?.sub) || 12;
  const pill = Number(ts?.pill) || sub;
  let w = density.segPx * 2;
  w += estimateBarText(seg.label, sub);
  if (seg.offline && density.countText) w += 4 + estimateBarText("Offline", pill);
  else if (seg.offline) w += 4 + BAR_DOT_PX;
  else if (seg.countLabel && density.countText) w += 4 + estimateBarText(`· ${seg.countLabel}`, pill);
  else if (seg.countLabel || seg.dot) w += 4 + BAR_DOT_PX;
  if (!seg.offline && seg.countLabel && density.countText && seg.dot) w += 4 + BAR_DOT_PX;
  return w;
}

/** The segmented control: 2px track padding, segments, 2px gaps and the hairline after Deck. */
export function jobBarWidth(segs, density, ts) {
  const list = Array.isArray(segs) ? segs : [];
  return 4 + list.reduce((s, seg) => s + jobSegmentWidth(seg, density, ts), 0)
    + BAR_SEG_GAP * Math.max(0, list.length - 1) + (list.some((x) => x.id === "deck") ? BAR_GROUP_GAP : 0);
}

/** Right cluster width at a density: job bar · Dump · separator · You · window buttons. */
export function barRightWidth(segs, density, ts, { windowButtons = false, you = null } = {}) {
  const sub = Number(ts?.sub) || 12;
  const dump = density.iconDump ? BAR_ICON_PX : 12 * 2 + 12 + 4 + estimateBarText("Dump", sub);
  const youSeg = you && typeof you === "object" ? you : { label: "You", countLabel: "" };
  const parts = [jobBarWidth(segs, density, ts), dump, 1, Math.max(BAR_ICON_PX, jobSegmentWidth(youSeg, density, ts))];
  if (windowButtons) parts.push(BAR_ICON_PX * 3 + 4);
  return parts.reduce((s, w) => s + w, 0) + (Number(density.gap) || BAR_GAP) * (parts.length - 1);
}

/**
 * The richest density whose right cluster fits the bar beside the left cluster's minimum.
 * `barPx` is the tabs block width in layout px; 0 (unknown) renders the full L0 bar.
 * Returns { density, need, room, fits }.
 */
export function pickBarDensity(segs, ts, barPx, { windowButtons = false, leftPad = 0, sidebarButton = false, you = null } = {}) {
  const w = Number(barPx);
  const room = Number.isFinite(w) && w > 0 ? w - BAR_PAD * 2 - leftPad - barLeftMin({ sidebarButton }) - BAR_CLUSTER_GAP : Infinity;
  for (const density of BAR_DENSITIES) {
    const need = barRightWidth(segs, density, ts, { windowButtons, you });
    if (need <= room) return { density, need, room, fits: true };
  }
  const density = BAR_DENSITIES[BAR_DENSITIES.length - 1];
  return { density, need: barRightWidth(segs, density, ts, { windowButtons, you }), room, fits: false };
}

/** Tabs block width (layout px): the window (÷ zoom) minus the sidebar and its divider when shown. */
export function tabsBlockWidth(tree, windowPx) {
  const win = Number(windowPx);
  if (!Number.isFinite(win) || win <= 0) return 0;
  if (!findLayoutNode(tree, "sidebar") || nodeHidden(tree, "sidebar")) return win;
  const side = findLayoutNode(tree, "sidebar");
  const divider = Number(own(own(side, "divider"), "width")) || 0;
  return Math.max(0, win - sidebarWidth(tree) - divider);
}

/** localStorage key for the per-space remembered panel choice (space ids are slug-checked). */
export function panelMemoryKey(spaceId) {
  const id = String(spaceId ?? "");
  return /^[A-Za-z0-9._/-]{1,96}$/.test(id) ? `steer-tabs:panel:${id}` : "";
}

/**
 * The panel choice a space may remember: only the docked drawer. The bar has no Files | Changes
 * buttons, so an older remembered "files" / "changes" reads as hidden rather than reopening a
 * panel nothing on the bar can close.
 */
export const PANEL_MEMORY_CHOICES = Object.freeze(["steer-drawer"]);
export function sanitizePanelChoice(raw) {
  const s = String(raw ?? "");
  return PANEL_MEMORY_CHOICES.includes(s) ? s : "";
}

/** Hide a Files or Changes panel left open by an older layout: nothing on the bar can close it. */
export function strayPanelCommands(tree) {
  const cur = panelSelection(tree);
  return cur && !PANEL_MEMORY_CHOICES.includes(cur) ? [["layout.hide", { id: "panel" }]] : [];
}

// ---- Layout command planners: pure lists of [command, args] the mods hand to run().

/**
 * Addresses Herdr lists live now (agents() plus terminals()), or null when either list could not be read
 * (missing on this build, or it threw), so nobody can tell. Pure: the mods read the two lists and pass them in.
 */
export function liveTerminalAddresses(agentList, terminalList) {
  if (!Array.isArray(agentList) || !Array.isArray(terminalList)) return null;
  const out = new Set();
  for (const t of [...agentList, ...terminalList]) {
    const addr = own(t, "address");
    if (typeof addr === "string" && addr) out.add(addr);
  }
  return out;
}

/**
 * Build a `pane.focus` command that hands keyboard focus back to the active terminal or pane.
 * Prefers `focus.terminal` first, then an explicit `fallbackTerminal` (e.g. pinned terminal),
 * then `focus.agent`, then `focus.pane`. Returns null when no target is known. A remembered
 * `fallbackTerminal` is used only when `live` (a Set from liveTerminalAddresses) lists it: after a
 * reboot or a closed tab it is gone, and focusing it only raises Herdr's "no such pane" error. An
 * unknown inventory (null) proves nothing, so the remembered terminal is skipped then too.
 */
export function terminalFocusCommand(focus, { fallbackTerminal = "", live = null } = {}) {
  const pinned = String(fallbackTerminal || "").trim();
  const remembered = pinned && live instanceof Set && live.has(pinned) ? pinned : "";
  const term = String(own(focus, "terminal") || remembered || own(focus, "agent") || "").trim();
  if (term && term.length <= 128) return ["pane.focus", { terminal: term }];
  const pane = String(own(focus, "pane") ?? "").trim();
  if (pane && pane.length <= 128) return ["pane.focus", { pane }];
  return null;
}

/** Leave Mission Control: the terminals come back if Deck hid them (peek off / `t`), Mission hides. */
function leaveMissionCommands(tree) {
  const cmds = [];
  if (nodeHidden(tree, TERMINALS_BLOCK_ID)) cmds.push(["layout.show", { id: TERMINALS_BLOCK_ID }]);
  cmds.push(["layout.hide", { id: MISSION_BLOCK_ID }]);
  return cmds;
}

/**
 * Switch between Coding Mode ("terminals") and Mission Control ("triage") by showing or hiding
 * the Mission block beside the always-mounted terminals, so tab clicks and tab keys stay live in
 * Deck. Entering Deck hides a docked drawer (one Deck on screen; steer-tabs restores it on the way
 * back) and, with Settings › Look › Terminal peek `off` (`peek`), the terminals beside Mission.
 */
export function stageSelectCommands(tree, child, { focus = null, fallbackTerminal = "", live = null, peek = "on" } = {}) {
  if (!isSteerLayout(tree) || !STAGE_CHILDREN.includes(child)) return [];
  if (child === "triage") {
    const cmds = [];
    if (panelSelection(tree)) cmds.push(["layout.hide", { id: "panel" }]);
    cmds.push(["layout.show", { id: MISSION_BLOCK_ID }]);
    if (peek === "off" && !nodeHidden(tree, TERMINALS_BLOCK_ID)) cmds.push(["layout.hide", { id: TERMINALS_BLOCK_ID }]);
    return cmds;
  }
  const cmds = leaveMissionCommands(tree);
  const refoc = terminalFocusCommand(focus, { fallbackTerminal, live });
  if (refoc) cmds.push(refoc);
  return cmds;
}

export function stageToggleCommands(tree, opts = {}) {
  return stageSelectCommands(tree, stageOf(tree) === "triage" ? "terminals" : "triage", opts);
}

/**
 * Right panel strip (Files | Changes | Deck): clicking the shown child hides the panel
 * (and hands keyboard focus back to the terminal when known); any other click shows the
 * panel on that child (leaving Mission Control if needed).
 */
export function panelToggleCommands(tree, child, { focus = null, fallbackTerminal = "", live = null } = {}) {
  if (!findLayoutNode(tree, "panel") || !PANEL_CHILDREN.includes(child)) return [];
  const inTerminals = stageOf(tree) !== "triage";
  if (inTerminals && panelSelection(tree) === child) {
    const cmds = [["layout.hide", { id: "panel" }]];
    const refoc = terminalFocusCommand(focus, { fallbackTerminal, live });
    if (refoc) cmds.push(refoc);
    return cmds;
  }
  const cmds = [];
  if (!inTerminals) cmds.push(...leaveMissionCommands(tree));
  cmds.push(["layout.show", { id: "panel" }]);
  cmds.push(["layout.select", { stack: "panel-body", child }]);
  return cmds;
}

/** Re-apply a remembered per-space panel choice ("" hides the panel). */
export function panelRestoreCommands(tree, choice) {
  if (!findLayoutNode(tree, "panel")) return [];
  const want = sanitizePanelChoice(choice);
  const cur = panelSelection(tree);
  if (want === cur) return [];
  if (!want) return [["layout.hide", { id: "panel" }]];
  return [["layout.show", { id: "panel" }], ["layout.select", { stack: "panel-body", child: want }]];
}

/**
 * Leaving Deck: bring back the drawer the space remembers docked (entering Deck hid it). Only ever
 * shows it; a space that remembers nothing keeps whatever panel state it has.
 */
export function drawerReturnCommands(tree, choice) {
  return sanitizePanelChoice(choice) ? panelRestoreCommands(tree, choice) : [];
}

/** Sidebar fold button: "rail" folds to the 44px icon rail and back; "hide" hides it. */
export function sidebarToggleCommands(tree, mode, { railPx = 44, expandedPx = 268 } = {}) {
  if (!findLayoutNode(tree, "sidebar")) return [];
  if (mode === "hide" || nodeHidden(tree, "sidebar")) return [["layout.toggle", { id: "sidebar" }]];
  const collapsed = isCollapsedWidth(sidebarWidth(tree));
  return [["layout.resize", { id: "sidebar", px: collapsed ? expandedPx : railPx }]];
}

/**
 * Layout / overlay props for a mod's init(p, cx). Real Herdr GPUI calls init with an undefined
 * first argument; the props live in herdr's props(). A non-empty plain `p` (unit tests, older
 * builds) still wins. Always returns a plain object; a throwing or non-object props() reads as {}.
 */
export function resolveModProps(p, readProps) {
  if (p && typeof p === "object" && !Array.isArray(p) && Object.keys(p).length) return p;
  let read = null;
  try {
    read = typeof readProps === "function" ? readProps() : null;
  } catch {
    read = null;
  }
  return read && typeof read === "object" && !Array.isArray(read) ? read : {};
}
