// One name per thing. The System team (the one `kind: "system"` workspace) is the same outlined
// `>_ <label>` chip wherever the team is named: composer, Deck filter, card and Detail badges,
// Activity group heads and rows, Live Teams and Playbooks group heads. Machines are named only by
// host (Live vitals head, Other boxes, host strip); the bare word stays the place (header pill).
// Every list reads: pinned System chip · hairline · businesses in config order.
// Loaded before state.js (whose boot config renders the composer tags), so it escapes on its own and
// reads WORKSPACE_LIST / ownerName only when called.

// The single System mark: the same geometry as shared/icons/terminal.svg (no second prompt icon).
const SYSTEM_MARK_SVG = `<svg class="team-mark" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="m3.2 5 3.3 3-3.3 3"/><path d="M8 11.5h4.8"/></svg>`;
const WS_DIVIDER_HTML = `<span class="ws-divider" aria-hidden="true"></span>`;

function chipEsc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));
}

function chipWorkspaces() {
  return typeof WORKSPACE_LIST !== "undefined" && Array.isArray(WORKSPACE_LIST) ? WORKSPACE_LIST : [];
}

function systemWorkspacePwa() {
  return chipWorkspaces().find(w => w && typeof w === "object" && w.kind === "system" && w.id) || null;
}

function systemOwnerPwa() {
  const sys = systemWorkspacePwa();
  return sys ? String(sys.id) : "";
}

function isSystemOwnerPwa(owner) {
  const id = systemOwnerPwa();
  return Boolean(id) && String(owner || "").toLowerCase() === id;
}

/** { system, rest }: the System workspace (or null) and the businesses in config order. */
function orderedWorkspacesPwa() {
  const list = chipWorkspaces().filter(w => w && typeof w === "object" && w.id);
  const system = systemWorkspacePwa();
  return { system, rest: list.filter(w => w !== system) };
}

/** Owner keys with System first (stable for the rest). */
function systemFirst(owners) {
  const id = systemOwnerPwa();
  if (!id || !owners.includes(id)) return owners;
  return [id, ...owners.filter(o => o !== id)];
}

/** Inner markup for a team name: `>_` mark + label for System, else the escaped label. */
function ownerMarkHtml(owner, label = ownerName(owner)) {
  return isSystemOwnerPwa(owner) ? `${SYSTEM_MARK_SVG}${chipEsc(label)}` : chipEsc(label);
}

/**
 * The one owner chip: `<span class="<cls>">Label</span>` for a business, and the outlined
 * `<span class="<cls> owner-chip is-system">>_ Label</span>` for the System team.
 */
function ownerChipHtml(owner, cls = "owner-label", label = ownerName(owner)) {
  const sys = isSystemOwnerPwa(owner);
  return `<span class="${cls}${sys ? " owner-chip is-system" : ""}">${ownerMarkHtml(owner, label)}</span>`;
}

/** Activity › Working groups: shared core order (System pinned first) with a local fallback. */
function groupWaitingByOwnerPwa(waiting) {
  const core = typeof window !== "undefined" ? window.SteerCore : null;
  if (core && typeof core.groupWaitingByOwner === "function") {
    return core.groupWaitingByOwner(waiting, { workspaces: chipWorkspaces() });
  }
  const groups = [];
  for (const w of waiting || []) {
    const owner = String(w.owner || "").toLowerCase() || "unknown";
    let g = groups.find(x => x.owner === owner);
    if (!g) { g = { owner, items: [] }; groups.push(g); }
    g.items.push(w);
  }
  const id = systemOwnerPwa();
  return systemFirst(groups.map(g => g.owner)).map(o => groups.find(g => g.owner === o)).map(g => (g.owner === id ? { ...g, isSystem: true } : g));
}
