// Fleet › Machine › Playbooks: what runs on the box, and when. Two filter toggles (Scheduled · On demand; none pressed =
// everything), Steer presets pinned on top, then one group per workspace that holds both its on-demand
// playbooks (e.g. Catch Up) and its scheduled routines. Every row opens the same Routine Inspector.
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
  const last = routineLastLabel(r, nowMs);
  const od = isOnDemandRoutine(r);
  return `<button class="routine-row is-${level} is-${state}${od ? " is-ondemand" : ""}" type="button" data-routine-owner="${esc(r.owner)}" data-routine-id="${esc(r.id)}"
      onclick="openRoutineInspector(this.dataset.routineOwner, this.dataset.routineId)">
    <span class="routine-row-top">
      <span class="tile-dot" aria-hidden="true"></span>
      <span class="routine-title">${esc(_routineName(r))}</span>
      ${od ? routineTriggerBadgeHtml() : routineKindBadgeHtml(r)}
    </span>
    <span class="routine-row-sub">
      <span class="routine-when">${esc(routineWhenLine(r, nowMs))}</span>
      ${last ? `<span class="routine-last">${esc(last)}</span>` : ""}
      <span class="routine-chev" aria-hidden="true">›</span>
    </span>
  </button>${state === "care" && typeof fixButtonHtml === "function" ? `<div class="fix-row is-solo is-routine">${fixButtonHtml("routine", r.id)}</div>` : ""}`;
}

function routineGroupsHtml(routines, nowMs = Date.now(), filter = playbookFilter) {
  return playbookGroupsFor(routines, filter).map(g => {
    const n = g.rows.length;
    // Presets › System group › hairline › businesses (the hairline is CSS on the group after System).
    return `<section class="routine-group${g.isSystem ? " is-system" : ""}" data-routine-group="${esc(g.owner)}">
      <div class="routine-group-h">${ownerChipHtml(g.owner, "routine-group-name", _routineOwnerLabel(g.owner))}<span class="routine-group-meta">${n} playbook${n === 1 ? "" : "s"}</span></div>
      <div class="routine-list">${g.rows.map(r => routineRowHtml(r, nowMs)).join("")}</div>
    </section>`;
  }).join("");
}

function playbookFiltersHtml() {
  return `<div class="pb-filters" role="group" aria-label="Filter playbooks">${PLAYBOOK_FILTERS.map(([key, label]) =>
    `<button class="pb-filter" type="button" data-pb-filter="${key}" aria-pressed="${playbookFilter[key] ? "true" : "false"}"
      onclick="togglePlaybookFilter(this.dataset.pbFilter)">${label}</button>`).join("")}</div>`;
}

// The last section of Machine: its own heading, then the filters, presets and workspace groups.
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
  return `<section class="pb-section" id="sysPlaybooks" aria-labelledby="sysPlaybooksH"><div class="sys-sec-h"><span id="sysPlaybooksH">Playbooks</span></div>${playbookFiltersHtml()}${presets}${groups}${empty}</section>`;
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
