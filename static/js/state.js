const OWNER_LABELS = {
  ops: "Ops", product: "Product", personal: "Personal"
};
const pulseTeams = { ops: "Ops", product: "Product" };
let STEER_CONFIG = {
  app_name: "Steer",
  owner_name: "Operator",
  host_label: "Steer Host",
  local_owner: "ops",
  dump_subject_sentinel: "operator-dump",
  demo_mode: false,
  workspaces: [
    { id: "ops", label: "Ops", letter: "O", aliases: ["ops", "infra"], full_team: true, show_in_pulse: true },
    { id: "product", label: "Product", letter: "P", aliases: ["product", "prod", "app"], full_team: true, show_in_pulse: true },
    { id: "personal", label: "Personal", letter: "M", aliases: ["personal", "me", "life"], full_team: false, show_in_pulse: false },
  ],
};
let WORKSPACE_LIST = STEER_CONFIG.workspaces.slice();
let WORKSPACE_ENRICHMENT = {};
let OWNER_NAME = "Operator";
let LOCAL_OWNER = "ops";
let TOOLS_ROLE = "platform-tools";
let DUMP_SUBJECT_SENTINEL = "operator-dump";
let STEER_APPEARANCE = {
  icon_preset: "heading-sweep",
  has_avatar: false,
  icon_rev: 2,
  icon_url: "/icon-active?v=2",
  presets: [
    { id: "heading-sweep", label: "Heading Sweep", full_name: "Heading Sweep", preview_url: "/static/icons/heading-sweep-180.png" },
  ],
};

function _escapeRegexChars(s) {
  return String(s || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function getExplicitOwnerPrefixRe() {
  const tokens = [];
  for (const ws of WORKSPACE_LIST) {
    if (ws && ws.id) tokens.push(String(ws.id));
    if (ws && Array.isArray(ws.aliases)) {
      for (const al of ws.aliases) {
        if (al) tokens.push(String(al));
      }
    }
  }
  const uniq = [...new Set(tokens.map(t => t.trim().toLowerCase()).filter(Boolean))];
  if (!uniq.length) return /^(?:ops|product|personal)\s*:/i;
  return new RegExp(`^(?:${uniq.map(_escapeRegexChars).join("|")})\\s*:`, "i");
}

function renderDumpQuickTags() {
  const qtags = typeof document !== "undefined" ? document.getElementById("dumpQuickTags") : null;
  if (!qtags) return;
  // Composer targets are always present: pinned System chip · hairline · businesses in config order.
  const { system, rest } = orderedWorkspacesPwa();
  const tag = ws => {
    const sel = typeof selectedDumpOwner !== "undefined" && selectedDumpOwner === ws.id ? " selected" : "";
    const sys = ws === system ? " is-system" : "";
    return `<button class="qtag${sys}${sel}" type="button" aria-pressed="${sel ? "true" : "false"}" data-owner="${chipEsc(ws.id)}">${ownerMarkHtml(ws.id, ws.label || ws.id)}</button>`;
  };
  const html = (system ? tag(system) + (rest.length ? WS_DIVIDER_HTML : "") : "") + rest.map(tag).join("");
  const key = `${system ? system.id : ""}|${WORKSPACE_LIST.map(w => `${w.id}:${w.label || ""}`).join(",")}`;
  if (qtags.dataset && qtags.dataset.renderedOwners === key) return;
  qtags.innerHTML = html;
  if (qtags.dataset) qtags.dataset.renderedOwners = key;
  if (typeof bindQuickTagButtons === "function") bindQuickTagButtons();
}

function applyClientConfig(cfg, sync = true) {
  if (!cfg || typeof cfg !== "object") return;
  STEER_CONFIG = cfg;
  if (cfg.owner_name) OWNER_NAME = String(cfg.owner_name);
  if (cfg.local_owner) LOCAL_OWNER = String(cfg.local_owner);
  if (cfg.tools_role) TOOLS_ROLE = String(cfg.tools_role);
  if (cfg.dump_subject_sentinel) DUMP_SUBJECT_SENTINEL = String(cfg.dump_subject_sentinel);
  if (Array.isArray(cfg.workspaces) && cfg.workspaces.length) {
    WORKSPACE_LIST = cfg.workspaces.slice();
    for (const k of Object.keys(OWNER_LABELS)) delete OWNER_LABELS[k];
    WORKSPACE_ENRICHMENT = {};
    for (const ws of WORKSPACE_LIST) {
      if (!ws || !ws.id) continue;
      OWNER_LABELS[ws.id] = ws.label || ws.id;
      if (ws.enrichment && typeof ws.enrichment === "object") {
        WORKSPACE_ENRICHMENT[ws.id] = ws.enrichment;
      }
    }
    if (typeof pulseTeams === "object" && pulseTeams !== null) {
      for (const k of Object.keys(pulseTeams)) delete pulseTeams[k];
      for (const ws of WORKSPACE_LIST) {
        if (ws && ws.id && (ws.pulse || ws.show_in_pulse)) pulseTeams[ws.id] = ws.label || ws.id;
      }
    }
    if (window.SteerCore) {
      if (!dumpOwnerUserSet) selectedDumpOwner = window.SteerCore.defaultComposerOwner(WORKSPACE_LIST) || null;
      renderDumpQuickTags();
      if (sync && typeof syncComposer === "function") syncComposer({ saveDraft: false });
    }
  }
}

function applyAppearanceState(ap) {
  if (!ap || typeof ap !== "object") return;
  STEER_APPEARANCE = { ...STEER_APPEARANCE, ...ap };
  if (typeof document === "undefined") return;
  const rev = Number(STEER_APPEARANCE.icon_rev) || 1;
  const updateLink = (sel, base) => {
    const el = document.querySelector(sel);
    if (el) el.setAttribute("href", `${base}?v=${rev}`);
  };
  updateLink('link[rel="apple-touch-icon"]', "/apple-touch-icon.png");
  updateLink('link[rel="icon"][type="image/png"]', "/icon-180.png");
  updateLink('link[rel="icon"][type="image/svg+xml"]', "/icon.svg");
  updateLink('link[rel="manifest"]', "/manifest.webmanifest");
}
const DRAFT_KEY = "desk_dump_draft_v1";
// HS94: the seen-set holds stable card ids (v1 held list indices, which shift when a card is hidden).
const FAMILY_SEEN_KEY = "steer_family_seen_v2";
const BALANCE_CAUGHT_UP = "All caught up — fresh cards arrive on the weekly curation pass.";
const BALANCE_REASONS = ["Too generic", "Wrong tone", "Not my season"];
// D68: calm 3-5 word eyebrows for the empty card; shuffled without repeats like family notes.
const ALL_CLEAR_BROWS = [
  "Nothing waiting on you", "Quiet on the deck", "Go be with them", "Pocket the phone now",
  "Smooth water right now", "Room to breathe today", "No fires to tend", "Hands free for now",
  "Take the slow road", "Clear skies from here", "Step away for now", "Still water on deck",
  "Nothing needs you now", "All quiet out here", "The deck is clear", "Go outside for a bit",
  "Enjoy the day", "Nothing on your plate", "The table is clear", "Calm seas today", "Easy does it",
  "Let the day unfold", "Breathe out slowly", "Nothing asking for you", "Off the hook", "Free to wander",
  "Be where you are", "Go take a walk", "Kettle on, feet up", "Slow day, no rush", "No rush at all",
  "All is well here", "The work is handled", "The crew has it", "Everything is humming along",
  "Quiet hands, open day", "Sun's out, phone down", "Look up for a while", "Watch the light change",
  "Go find some air", "Nothing pressing right now", "The inbox can wait", "Leave it for later",
  "A good time to rest", "Rest is allowed today", "Put your feet up", "Nothing on the line",
  "Calm across the board", "Steady and quiet here", "Go play outside", "Let it be easy",
  "Enjoy the quiet", "Soak in the quiet", "Gentle pace today", "Low tide, no worries",
  "Nothing left to decide", "Decisions all made", "You are all caught up", "Caught up and clear",
  "Zero asks right now", "No asks pending", "Nothing in the queue", "The queue is resting",
  "Glassy water out there", "Wind at your back", "Fair winds today", "Drift for a while",
  "Float a little", "Wander a little", "Linger a little longer", "Stay out a while", "Take the long way",
  "Nowhere you need to be", "Go hug your people", "Be with your people", "Time for your people",
  "The phone can rest", "Screens down, eyes up", "Eyes up, shoulders down", "Unclench your jaw",
  "Drop your shoulders", "Long breath in", "Slow breath out", "In no hurry", "Nothing to chase",
  "Nothing to fix", "Nothing to answer", "Nothing to approve", "Nothing needs a yes",
  "Clean slate for now", "Blank page, quiet mind", "Clear desk, clear head", "Quiet mind, open hands",
  "All settled for now", "Everything is settled", "Settled and still", "All is calm",
  "Calm and accounted for", "Peace and quiet here", "Just the breeze", "Just birdsong now",
  "Listen to the birds", "Hear the wind", "Feel the sun", "Find some shade", "Sit in the sun",
  "Coffee while it's hot", "Tea while it's warm", "Finish your coffee", "Water the plants",
  "Barefoot kind of day", "Slow stroll weather", "Good day for a walk", "Good day to wander",
  "Good day to unplug", "Unplug for a bit", "Off the clock", "Nothing on deck", "Clear decks all round",
  "The decks are swept", "Swept and tidy", "All tidy here", "Shipshape and quiet", "The harbor is calm",
  "Safe in the harbor", "Anchored and easy", "Sails down, all calm", "Moored for now",
  "Easy current today", "The river is slow", "Let the river run", "Gentle current here",
  "Soft landing today", "Nothing tugging at you", "Nobody needs a thing", "No one is waiting",
  "Your time is yours", "The hour is yours", "This day is yours", "Yours to spend freely",
  "Spend it how you like", "Do as you please", "Follow your nose", "Chase the light",
  "The light is good", "Let the light in", "Open a window", "Fresh air break", "Stretch your legs",
  "Roll your shoulders", "Take a deep breath", "Nothing but sky", "Big sky, small worries",
  "No worries here", "Worry can wait", "It can all wait", "Everything keeps till later", "It will keep",
  "Nothing will spoil", "Nothing is burning", "No smoke, no fire", "Pilot light only",
  "Low hum, all good", "Running quiet and smooth", "The machines are humming", "The team has it",
  "Every base covered", "You can step back", "Step back and breathe", "Lean back a little",
  "Kick back a little", "Lay low for a while", "Lie in the grass", "Watch the clouds",
  "Count the clouds", "Cloud watching weather", "Head outside a while", "Porch sitting weather",
  "Hammock sort of day", "Window seat weather", "Long lunch allowed", "Naps are encouraged",
  "Rest, then wander", "Wander, then rest", "Be here now", "Present and unhurried", "Unhurried and well",
  "Nothing to prove today", "Nothing to tend", "Go dig in the dirt", "Hands in the soil",
  "Kids over keyboards", "Family first today", "Home comes first today", "Dinner over decisions",
  "People over pings", "Play over pings", "Silence on the wire", "All channels quiet", "Not a peep",
  "Not a single ask", "Quiet on every front", "Rest easy now", "Nothing for now", "Fold the laptop shut",
  "Close the lid", "Leave the phone inside", "Phone face down", "Let the screen sleep",
  "Gone fishing, in spirit", "The pond is still", "Mirror calm today", "Flat calm water",
  "No waves today", "Tide is out", "A slack tide hour"
];
const CLEAR_BROW_SEEN_KEY = "steer_clear_brow_seen_v1";
const VIEW_KEY = "steer_active_view_v1";
const NAV_CACHE = "steer-nav-v1";
const NAV_KEY = "/__pending_nav__";
const CARD_CODE_RE = /^[A-Z]{1,3}[1-9][0-9]{0,4}$/;
const PENDING_NAV_MAX_AGE_MS = 120000;
let viewEpoch = 0;
let userChangedView = false;

let _bodyScrollLockY = null;

function _syncBodyOverflow() {
  globalThis.scheduleViewportSync?.();
  const d = document.getElementById("detailPage");
  const rd = document.getElementById("readerPage");
  const s = document.getElementById("sysPage");
  const you = document.getElementById("youPage");
  const rp = document.getElementById("routinePage");
  const lb = document.getElementById("lightbox");
  const setSheet = document.getElementById("settingsSheet");
  const balSheet = document.getElementById("balanceSheet");
  const mixSheet = document.getElementById("mixSheet");
  const snooze = document.getElementById("snoozeBackdrop");
  const detailOpen = !!(d && d.classList.contains("open")) || !!(rd && rd.classList.contains("open"));
  const sysOpen = !!(s && s.classList.contains("open")) || !!(you && you.classList.contains("open"))
    || !!(rp && rp.classList.contains("open"));
  const lbOpen = !!(lb && lb.classList.contains("open"));
  const sheetOpen = Boolean(
    (setSheet && !setSheet.hidden)
    || (balSheet && !balSheet.hidden)
    || (mixSheet && !mixSheet.hidden)
    || (snooze && snooze.classList.contains("open"))
  );
  const anyOpen = detailOpen || sysOpen || lbOpen || sheetOpen;
  const docEl = document.documentElement;
  const detailScroll = document.getElementById("detailScroll");
  const sysScroll = document.getElementById("sysScroll");
  const routineScroll = rp ? rp.querySelector(".detail-scroll") : null;
  const actScroll = document.getElementById("activityScroll");

  if (lbOpen || sheetOpen) {
    if (_bodyScrollLockY === null) {
      _bodyScrollLockY = (typeof window !== "undefined" && typeof window.scrollY === "number")
        ? window.scrollY
        : 0;
      document.body.style.position = "fixed";
      document.body.style.top = `-${_bodyScrollLockY}px`;
      document.body.style.left = "0";
      document.body.style.right = "0";
      document.body.style.width = "100%";
    }
    if (docEl && docEl.style) docEl.style.overflow = "hidden";
    document.body.style.overflow = "hidden";
    for (const sc of [detailScroll, sysScroll, routineScroll, actScroll]) {
      if (sc && sc.style) {
        sc.style.overflow = "hidden";
        sc.style.touchAction = "none";
      }
    }
    return;
  }

  for (const sc of [detailScroll, sysScroll, routineScroll, actScroll]) {
    if (sc && sc.style) {
      sc.style.overflow = "";
      sc.style.touchAction = "";
    }
  }
  if (_bodyScrollLockY !== null) {
    const restoreY = _bodyScrollLockY;
    _bodyScrollLockY = null;
    document.body.style.position = "";
    document.body.style.top = "";
    document.body.style.left = "";
    document.body.style.right = "";
    document.body.style.width = "";
    if (typeof window !== "undefined" && typeof window.scrollTo === "function") {
      window.scrollTo(0, restoreY);
    }
  }
  if (docEl && docEl.style) docEl.style.overflow = anyOpen ? "hidden" : "";
  document.body.style.overflow = anyOpen ? "hidden" : "";
}
function _hideDetailPage() {
  const page = document.getElementById("detailPage");
  if (!page) return;
  // The contextual composer never outlives the sheet it was raised on (its draft stays per kind:id); nor does a reply dock.
  if (typeof closeContextComposer === "function") closeContextComposer({ restoreFocus: false, page });
  if (typeof closeReplyDock === "function") closeReplyDock({ restoreFocus: false });
  page.classList.remove("open", "dragging");
  page.style.transform = "";
  page.setAttribute("aria-hidden", "true");
  if (typeof releaseImageWatches === "function") releaseImageWatches(page); // D511: a hidden Detail never fetches
  activeDetailCode = null;
  activeDetailItem = null;
}
// You (Later, History; Settings rises over it as a sheet). Detail stacks over it, so Back returns there.
function _hideYouPage(clearPersisted = true) {
  const page = document.getElementById("youPage");
  if (!page) return;
  const wasOpen = page.classList.contains("open");
  if (clearPersisted && wasOpen) setPersistedView("feed");
  page.classList.remove("open", "dragging");
  page.style.transform = "";
  page.setAttribute("aria-hidden", "true");
}
// keepUnderDetail: Detail stacks over an open Fleet (a Working row, an alert's Open card), so Back returns to it.
function _hideSystemPage(clearPersisted = true, keepUnderDetail = false) {
  const open = document.getElementById("sysPage");
  if (keepUnderDetail && open && open.classList.contains("open")) return;
  if (clearPersisted && open && open.classList.contains("open")) setPersistedView("feed");
  // HS322: the Routine Inspector stacks on Fleet › Machine and never outlives it.
  if (typeof closeRoutineInspector === "function") closeRoutineInspector({ restoreFocus: false });
  const page = document.getElementById("sysPage");
  if (!page) return;
  if (typeof closeContextComposer === "function") closeContextComposer({ restoreFocus: false, page });
  page.classList.remove("open", "dragging");
  page.style.transform = "";
  page.setAttribute("aria-hidden", "true");
}

// A door view restores on reopen: "system:agents" | "system:machine" (Fleet) or "you" | "you:history" (You).
// Every older value migrates through steer_core doorForView: "system", "system:live" / "system:playbooks",
// "system:activity[:working|later|history]", a bare "activity[:<filter>]", ... Anything else is the feed.
function _doorView(v) {
  const core = typeof window !== "undefined" && window.SteerCore;
  if (!core || typeof core.doorForView !== "function") return "";
  const raw = String(v || "");
  if (!/^(system|activity|you)(:|$)/.test(raw)) return "";
  const d = core.doorForView(raw);
  if (d.door === "fleet") return `system:${d.tab}`;
  if (d.door === "you") return d.tab === "history" ? "you:history" : "you";
  return "";
}
function isDoorView(view) { return Boolean(_doorView(view)); }
function getPersistedView() {
  try {
    return _doorView(localStorage.getItem(VIEW_KEY) || "feed") || "feed";
  } catch (_) { return "feed"; }
}
function setPersistedView(view) {
  try { localStorage.setItem(VIEW_KEY, _doorView(view) || "feed"); } catch (_) {}
}
// Reopen the door a persisted view names (getPersistedView's value).
function openDoorView(view) {
  const v = _doorView(view);
  if (v.startsWith("system:")) return openSystemPage(false, "", v.slice(7));
  if (v.startsWith("you")) return openYouPage(v === "you:history" ? "history" : "later");
  return null;
}
async function consumePendingNotificationNav() {
  if (!("caches" in window)) return "";
  try {
    const cache = await caches.open(NAV_CACHE);
    const res = await cache.match(NAV_KEY);
    if (!res) return "";
    await cache.delete(NAV_KEY);
    const data = await res.json().catch(() => null);
    if (!data || typeof data.code !== "string") return "";
    const code = data.code.trim().toUpperCase();
    const age = Date.now() - Number(data.at || 0);
    if (!CARD_CODE_RE.test(code) || age < -5000 || age > PENDING_NAV_MAX_AGE_MS) return "";
    return code;
  } catch (_) {
    return "";
  }
}
let familyNotes = [];
let currentFamilyNote = null;
let balanceDeckTotal = 0;
let balanceDeckRev = "";
const balanceSuppressed = new Set();
const balanceUpvoted = new Set(); // quotes upvoted this session; the card stays
let balanceSheetCardId = null;
let balanceReason = "";
let currentClearBrow = null;
let allItems = [];
let parkedActionItems = [];
let snoozedItems = [];
let waitingItems = [];
let activityFreshness = "pending"; // where waitingItems came from: pending, cached or live
let catchupCooldowns = {};
let activeOwner = "all";
let sortDir = "newest";
let knownCodes = null;
let newlyArrivedCodes = new Set();
let activeDetailCode = null;
let activeDetailItem = null;
let snoozeTargetCode = null;
let selectedDumpOwner = null;
let dumpOwnerUserSet = false;
let lastTapPos = null;
let pushEndpoint = "";
const inAppToastedCodes = new Set();

// D441: the shell opens from the device before the server is asked, so page code runs before this open is
// signed in. Until this open's own /api/state request has come back as a recognizable Steer answer
// (loadState() calls confirmOpen() then, and never for an offline or failed open) the page is read-only:
// a matching stored deck may be read, and nothing the device kept for the operator (the unsent draft, a
// tab's reply and context drafts, the queued actions and their conflicts) is shown, sent or written over.
// Storage keeps the keys and shapes it always had. The boot config (/config.js) names no one.
let steerOpenConfirmed = false;
// Why this open is still read-only; "" once it is confirmed.
function steerReadOnlyLabel() {
  if (steerOpenConfirmed) return "";
  const off = (typeof offlineModeActive !== "undefined" && offlineModeActive) || (typeof isDeviceOffline === "function" && isDeviceOffline());
  return off ? "Offline: read only" : "Waiting for Steer…";
}
// Shows it: the Home composer is inert (it ships that way in index.html) and carries the label; offline,
// the stored deck's controls are dimmed (html[data-read-only], components.css).
function syncReadOnly() {
  const label = steerReadOnlyLabel();
  const box = document.getElementById("composer");
  if (box) box.inert = Boolean(label);
  const root = document.documentElement;
  if (root && root.toggleAttribute) root.toggleAttribute("data-read-only", label === "Offline: read only");
  if (typeof syncComposer === "function") syncComposer({ saveDraft: false });
}
// Every control that sends, queues, or opens a composer over a kept draft asks this first.
function steerReadOnly(quiet = false) {
  const label = steerReadOnlyLabel();
  if (label && !quiet && typeof toast === "function") toast(label);
  return Boolean(label);
}
function confirmOpen() {
  if (steerOpenConfirmed || steerSignedOut) return undefined;
  steerOpenConfirmed = true;
  if (typeof restoreDumpDraft === "function") restoreDumpDraft();
  syncReadOnly();
  return typeof refreshOfflineOutboxCache === "function" ? refreshOfflineOutboxCache().catch(() => {}) : undefined;
}

/* A workspace id is data: read by own key only, so a retired id such as `constructor` is shown as itself. */
function ownerName(key) { return (Object.hasOwn(OWNER_LABELS, key) && OWNER_LABELS[key]) || key; }

if (typeof __STEER_BOOT_CONFIG__ !== "undefined" && __STEER_BOOT_CONFIG__) {
  applyClientConfig(__STEER_BOOT_CONFIG__, false);
} else if (typeof window !== "undefined" && window.__STEER_BOOT_CONFIG__) {
  applyClientConfig(window.__STEER_BOOT_CONFIG__, false);
}
if (typeof window !== "undefined" && window.__STEER_BOOT_APPEARANCE__) {
  applyAppearanceState(window.__STEER_BOOT_APPEARANCE__);
}
