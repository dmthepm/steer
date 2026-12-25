// Fleet › Machine › Playbooks: what runs on the box, and when. A plain count of what runs, two filter toggles
// (Scheduled · On demand; none pressed = everything), then one hairline list in the shape of Fleet › Agents: a line
// per workspace that opens to its playbooks. A folded workspace still shows any playbook that needs a look. Steer's
// optional built-in playbooks follow behind their own fold. Every row opens the same Routine Inspector.
// Rows read /api/system `routines[]` (shared `steer_core.playbookGroups`); presets come from routines.js.
let playbookFilter = { scheduled: false, onDemand: false };

const PLAYBOOK_FILTERS = [["scheduled", "Scheduled"], ["onDemand", "On demand"]];

function isOnDemandRoutine(r) {
  return window.SteerCore.routineTrigger(r) === "on-demand";
}

// Shared grouping (steer_core.playbookGroups): workspace order, filter, System first.
function playbookGroupsFor(routines, filter = playbookFilter) {
  const order = (Array.isArray(WORKSPACE_LIST) ? WORKSPACE_LIST : []).map(w => w && w.id).filter(Boolean);
  return window.SteerCore.playbookGroups(routines, { teamOrder: order, filter, workspaces: WORKSPACE_LIST });
}

function presetsShown(filter = playbookFilter) {
  return window.SteerCore.playbookPresetsVisible(filter);
}

function routineRowHtml(r, nowMs = Date.now()) {
  const state = routineState(r);
  const level = ROUTINE_STATE_META[state].level;
  const { when, last } = window.SteerCore.playbookRowLine(r, nowMs);
  return `<button class="routine-row is-${level} is-${state}${isOnDemandRoutine(r) ? " is-ondemand" : ""}" type="button" data-routine-owner="${esc(r.owner)}" data-routine-id="${esc(r.id)}"
      onclick="openRoutineInspector(this.dataset.routineOwner, this.dataset.routineId)">
    <span class="tile-dot" aria-hidden="true"></span>
    <span class="routine-title">${esc(_routineName(r))}</span>
    <span class="routine-row-sub"><span class="routine-when">${esc(when)}</span>${last ? `<span class="routine-last">${esc(last)}</span>` : ""}</span>
    ${TEAM_CHEV}
  </button>${state === "care" && typeof fixButtonHtml === "function" ? `<div class="fix-row is-solo is-routine">${fixButtonHtml("routine", r.id)}</div>` : ""}`;
}

// One disclosure line, shared by the workspaces and the built-in playbooks: dot, name, chevron, then the summary.
function playbookFaceHtml({ key, open, level, nameHtml, name, line, bodyId }) {
  return `<button class="routine-group-face is-${level}" type="button" data-tile-key="${esc(key)}" aria-expanded="${open}"${open ? ` aria-controls="${esc(bodyId)}"` : ""} aria-label="${esc(`${name}: ${line}`)}" onclick="toggleSystemTile(this)">
      <span class="routine-face-top"><span class="tile-dot" aria-hidden="true"></span>${nameHtml}${TEAM_CHEV}</span><span class="routine-group-meta">${esc(line)}</span></button>`;
}

function routineGroupsHtml(routines, nowMs = Date.now(), filter = playbookFilter) {
  const core = window.SteerCore;
  const groups = playbookGroupsFor(routines, filter).map(g => {
    const { key, open } = core.playbookFold(openSystemTiles, g.owner, filter);
    const { line, level } = core.playbookGroupLine(g.rows, nowMs);
    const name = _routineOwnerLabel(g.owner), bodyId = `sys-pb-body-${g.owner}`;
    const rows = core.playbookRowsShown(g.rows, open);
    return `<section class="routine-group${open ? " is-open" : ""}${g.isSystem ? " is-system" : ""}" data-routine-group="${esc(g.owner)}">
      ${playbookFaceHtml({ key, open, level, name, line, bodyId, nameHtml: ownerChipHtml(g.owner, "routine-group-name", name) })}
      ${rows.length ? `<div class="routine-rows" id="${esc(bodyId)}">${rows.map(r => routineRowHtml(r, nowMs)).join("")}</div>` : ""}
    </section>`;
  }).join("");
  return groups ? `<div class="routine-list">${groups}</div>` : "";
}

function playbookFiltersHtml() {
  return `<div class="pb-filters" role="group" aria-label="Filter playbooks">${PLAYBOOK_FILTERS.map(([key, label]) =>
    `<button class="pb-filter" type="button" data-pb-filter="${key}" aria-pressed="${playbookFilter[key] ? "true" : "false"}"
      onclick="togglePlaybookFilter(this.dataset.pbFilter)">${label}</button>`).join("")}</div>`;
}

// The last section of Machine: its heading and plain count, the filters, the workspaces, then the built-in playbooks.
function renderPlaybooksSection(data) {
  const presets = presetsShown() && typeof presetSectionHtml === "function" ? presetSectionHtml(data) : "";
  let groups = "";
  if (Array.isArray(data.routines)) {
    groups = routineGroupsHtml(data.routines);
  } else if (!playbookFilter.onDemand) {
    // Older servers without routines[]: their read-only Routines tiles.
    const g = window.SteerCore.machineTileGroups(data).find(x => x.id === "routines");
    if (g && typeof tileGroupHtml === "function") groups = tileGroupHtml(g);
  }
  const filtered = playbookFilter.scheduled !== playbookFilter.onDemand;
  const empty = presets || groups ? ""
    : `<div class="sys-empty">${filtered ? `No ${playbookFilter.onDemand ? "on-demand" : "scheduled"} playbooks yet.` : "No playbooks yet."}</div>${!filtered && typeof setupRowHtml === "function" ? setupRowHtml("playbooks") : ""}`;
  const counts = window.SteerCore.playbookCountsLine(data.routines);
  return `<section class="pb-section" id="sysPlaybooks" aria-labelledby="sysPlaybooksH"><div class="sys-sec-h"><span id="sysPlaybooksH">Playbooks</span></div>${counts ? `<p class="pb-counts">${esc(counts)}</p>` : ""}${playbookFiltersHtml()}${groups}${presets}${empty}</section>`;
}

function togglePlaybookFilter(key) {
  if (key !== "scheduled" && key !== "onDemand") return;
  playbookFilter = { ...playbookFilter, [key]: !playbookFilter[key] };
  if (typeof triggerHaptic === "function") triggerHaptic();
  if (typeof lastSystemData === "undefined" || !lastSystemData) return;
  renderSystemPage(lastSystemData);
  const again = document.querySelector(`.pb-filter[data-pb-filter="${key}"]`);
  if (again) try { again.focus({ preventScroll: true }); } catch (_) {}
}
