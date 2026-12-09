// System › Playbooks: what runs, and when. Two filter toggles (Scheduled · On demand; none pressed =
// everything), Steer presets pinned on top, then one group per workspace that holds both its on-demand
// playbooks (e.g. Catch Up) and its scheduled routines. Every row opens the same Routine Inspector.
// Rows read /api/system `routines[]` (shared `steer_core.playbookGroups`); presets come from routines.js.
let playbookFilter = { scheduled: false, onDemand: false };

const PLAYBOOK_FILTERS = [["scheduled", "Scheduled"], ["onDemand", "On demand"]];

function isOnDemandRoutine(r) {
  const fn = window.SteerCore && window.SteerCore.routineTrigger;
  if (typeof fn === "function") return fn(r) === "on-demand";
  return String(r && r.trigger || "") === "on-demand";
}

// Shared grouping with a local fallback until the module loads (no filter, server order).
function playbookGroupsFor(routines, filter = playbookFilter) {
  const order = (Array.isArray(WORKSPACE_LIST) ? WORKSPACE_LIST : []).map(w => w && w.id).filter(Boolean);
  const fn = window.SteerCore && window.SteerCore.playbookGroups;
  if (typeof fn === "function") return fn(routines, { teamOrder: order, filter, workspaces: WORKSPACE_LIST });
  const by = new Map();
  for (const r of (Array.isArray(routines) ? routines : []).filter(_routineValid)) {
    if (!by.has(r.owner)) by.set(r.owner, []);
    by.get(r.owner).push(r);
  }
  return systemFirst([...by.keys()]).map(owner => [owner, by.get(owner)]).map(([owner, rows]) => ({ owner, isSystem: isSystemOwnerPwa(owner), rows, onDemand: rows.filter(isOnDemandRoutine).length, scheduled: rows.filter(r => !isOnDemandRoutine(r)).length }));
}

function presetsShown(filter = playbookFilter) {
  const fn = window.SteerCore && window.SteerCore.playbookPresetsVisible;
  return typeof fn === "function" ? fn(filter) : !(filter.onDemand && !filter.scheduled);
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

function renderPlaybooksSegment(data) {
  const presets = presetsShown() && typeof presetSectionHtml === "function" ? presetSectionHtml(data) : "";
  let groups = "";
  if (Array.isArray(data.routines)) {
    groups = routineGroupsHtml(data.routines);
  } else if (!playbookFilter.onDemand) {
    // Older servers without routines[]: their read-only Routines tiles.
    const fn = window.SteerCore && window.SteerCore.machineTileGroups;
    const g = typeof fn === "function" ? fn(data).find(x => x.id === "routines") : null;
    if (g && typeof tileGroupHtml === "function") groups = tileGroupHtml(g);
  }
  const filtered = playbookFilter.scheduled !== playbookFilter.onDemand;
  const empty = presets || groups ? ""
    : `<div class="sys-empty">${filtered ? `No ${playbookFilter.onDemand ? "on-demand" : "scheduled"} playbooks yet.` : "No playbooks yet."}</div>${!filtered && typeof setupRowHtml === "function" ? setupRowHtml("playbooks") : ""}`;
  return `${playbookFiltersHtml()}${presets}${groups}${empty}`;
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
