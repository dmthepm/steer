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
// Actions Focus + System = Live | Playbooks: actions / live / playbooks are top-level views; "system"
// (smart landing), "settings" (the gear view) and the old "fleet" / "machine" names stay accepted
// aliases for older senders (fleet → live, machine → playbooks).
export const NAV_VIEWS = new Set(["deck", "actions", "activity", "live", "playbooks", "fleet", "machine", "system", "settings"]);
export const PANEL_CHILDREN = Object.freeze(["files", "changes", "steer-drawer"]);
export const STAGE_CHILDREN = Object.freeze(["terminals", "triage"]);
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
  const sys = own(src, "sysLevel");
  return {
    total: count(own(src, "total")),
    urgent: count(own(src, "urgent")),
    actions: count(own(src, "actions")),
    sysLevel: SYS_LEVELS.has(sys) ? sys : "ok",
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

/** The Steer layout is the one with the stage stack (terminals | triage). */
export function isSteerLayout(tree) {
  return Boolean(findLayoutNode(tree, "stage") && findLayoutNode(tree, "triage-steer"));
}

/**
 * Is a Steer view of this role on screen? Outside the Steer layout (standalone mod, a pane
 * or a window) Herdr gives no stack to inspect, so the view counts as visible and the
 * lease alone keeps polling single. Inside it, the stage and panel stacks decide.
 */
export function roleVisible(tree, role) {
  if (!STEER_ROLES.has(role)) return false;
  if (!isSteerLayout(tree)) return true;
  const stage = stackActive(tree, "stage");
  if (role === "mission") return stage === "triage" && !nodeHidden(tree, "triage-steer");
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

/** Badge owner key for a Herdr space: its name (or a workspace whose id/label/alias matches). */
export function ownerKeyForSpace(space, workspaces = []) {
  const name = String(own(space, "name") ?? "").trim().toLowerCase();
  if (!name) return "";
  for (const w of Array.isArray(workspaces) ? workspaces : []) {
    if (!w || typeof w !== "object") continue;
    const id = slugKey(own(w, "id"));
    const label = String(own(w, "label") ?? "").trim().toLowerCase();
    const aliases = Array.isArray(own(w, "aliases")) ? own(w, "aliases").map((a) => String(a || "").toLowerCase()) : [];
    if (id && (name === id || name === label || aliases.includes(name))) return id;
  }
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

/** Mode toggle model: `Terminals | Steer · N` with an urgent (red) or watch (amber) dot. */
export function modeToggleView(badge, stage) {
  const b = readSteerBadge(badge);
  const dot = b.urgent > 0 || b.sysLevel === "crit" ? "urgent" : b.sysLevel === "warn" ? "watch" : "";
  return {
    active: stage === "triage" ? "triage" : "terminals",
    steerLabel: b.total ? `Steer · ${b.total > 99 ? "99+" : b.total}` : "Steer",
    dot,
    offline: b.offline,
  };
}

/** Right panel strip model: Files | Changes | Deck · N (N = open + parked actions). */
export function panelStripView(badge, selection) {
  const b = readSteerBadge(badge);
  return [
    { child: "files", label: "Files", active: selection === "files" },
    { child: "changes", label: "Changes", active: selection === "changes" },
    { child: "steer-drawer", label: b.total ? `Deck · ${b.total > 99 ? "99+" : b.total}` : "Deck", active: selection === "steer-drawer" },
  ];
}

/** localStorage key for the per-space remembered panel choice (space ids are slug-checked). */
export function panelMemoryKey(spaceId) {
  const id = String(spaceId ?? "");
  return /^[A-Za-z0-9._/-]{1,96}$/.test(id) ? `steer-tabs:panel:${id}` : "";
}

export function sanitizePanelChoice(raw) {
  const s = String(raw ?? "");
  return PANEL_CHILDREN.includes(s) ? s : "";
}

// ---- Layout command planners: pure lists of [command, args] the mods hand to run().

/**
 * Build a `pane.focus` command that hands keyboard focus back to the active terminal or pane.
 * Prefers `focus.terminal` first, then an explicit `fallbackTerminal` (e.g. pinned terminal),
 * then `focus.agent`, then `focus.pane`. Returns null when no target is known.
 */
export function terminalFocusCommand(focus, { fallbackTerminal = "" } = {}) {
  const term = String(own(focus, "terminal") || fallbackTerminal || own(focus, "agent") || "").trim();
  if (term && term.length <= 128) return ["pane.focus", { terminal: term }];
  const pane = String(own(focus, "pane") ?? "").trim();
  if (pane && pane.length <= 128) return ["pane.focus", { pane }];
  return null;
}

/** Switch the stage stack between Coding Mode ("terminals") and Mission Control ("triage"). */
export function stageSelectCommands(tree, child, { focus = null, fallbackTerminal = "" } = {}) {
  if (!findLayoutNode(tree, "stage") || !STAGE_CHILDREN.includes(child)) return [];
  const cmds = [["layout.select", { stack: "stage", child }]];
  if (child === "terminals") {
    const refoc = terminalFocusCommand(focus, { fallbackTerminal });
    if (refoc) cmds.push(refoc);
  }
  return cmds;
}

export function stageToggleCommands(tree, opts = {}) {
  const cur = stackActive(tree, "stage");
  return stageSelectCommands(tree, cur === "triage" ? "terminals" : "triage", opts);
}

/**
 * Right panel strip (Files | Changes | Deck): clicking the shown child hides the panel
 * (and hands keyboard focus back to the terminal when known); any other click shows the
 * panel on that child (leaving Mission Control if needed).
 */
export function panelToggleCommands(tree, child, { focus = null, fallbackTerminal = "" } = {}) {
  if (!findLayoutNode(tree, "panel") || !PANEL_CHILDREN.includes(child)) return [];
  const inTerminals = stackActive(tree, "stage") !== "triage";
  if (inTerminals && panelSelection(tree) === child) {
    const cmds = [["layout.hide", { id: "panel" }]];
    const refoc = terminalFocusCommand(focus, { fallbackTerminal });
    if (refoc) cmds.push(refoc);
    return cmds;
  }
  const cmds = [];
  if (!inTerminals) cmds.push(["layout.select", { stack: "stage", child: "terminals" }]);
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
