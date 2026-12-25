// the Routine Inspector sheet (pipeline strip, key facts, the skill's SKILL.md, and the shared composer
// dock that sends only on submit) behind every System › Playbooks row (playbooks.js renders the rows).
// It reads GET /api/routine/<owner>/<id>. On-demand playbooks (`trigger: "on-demand"`) lead with their
// trigger instead of a schedule, and Catch Up's Run now asks the workspace for a catch-up directly.
// Steer presets (`routine_presets[]`, owner `steer`) list below them with a 1-tap switch and a slot select.
const ROUTINE_OWNER_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;
const ROUTINE_ID_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/;
const ROUTINE_STEER_MAX = 1000;
let routineInspector = null;
let routineInspectorEpoch = 0;

// Playbook view-models (kind, state, schedule words, when / last lines, pipeline, chips) are shared with
// Herdr Desktop in steer_core.js; these names read them at call time.
const _rc = () => window.SteerCore;
function routineKind(r) { return _rc().routineKind(r); }
function routineTitle(id) { return _rc().routineTitle(id); }
function routineState(r) { return _rc().routineState(r); }
function routineScheduleHuman(schedule, tz, nowMs) { return _rc().routineScheduleHuman(schedule, tz, nowMs); }
function routineWhenLine(r, nowMs) { return _rc().routineWhenLine(r, nowMs); }
function routineLastLabel(r, nowMs) { return _rc().routineLastLabel(r, nowMs); }
function routineChips(r) { return _rc().routineChips(r); }
function _routineDuration(secs) { return _rc().routineDuration(secs); }
function _routineTs(iso) { return _rc().routineTs(iso); }

const ROUTINE_STATE_META = {
  ok: { level: "ok", badge: "Active" },
  running: { level: "ok", badge: "Running" },
  care: { level: "warn", badge: "Needs care" },
  off: { level: "unknown", badge: "Off" },
  expired: { level: "unknown", badge: "Expired" },
};

function _routineOwnerLabel(owner) {
  if (owner === PRESET_OWNER) return "Built-in playbook";
  return typeof ownerName === "function" ? ownerName(owner) : String(owner || "");
}

function _routineName(r) {
  return r && typeof r.title === "string" && r.title.trim() ? r.title.trim() : routineTitle(r && r.id);
}

function _routineValid(r) {
  return Boolean(r && typeof r === "object" && ROUTINE_OWNER_RE.test(String(r.owner || "")) && ROUTINE_ID_RE.test(String(r.id || "")));
}

function routineTriggerBadgeHtml() {
  return `<span class="routine-kind is-ondemand">On demand</span>`;
}

function routineKindBadgeHtml(r) {
  const k = routineKind(r);
  return `<span class="routine-kind is-${k}">${esc(_rc().ROUTINE_KIND_LABELS[k])}</span>`;
}

// ---- Inspector sheet --------------------------------------------------------------------------

function routinePipelineSteps(r, nowMs = Date.now()) {
  return _rc().routinePipelineSteps(r, nowMs, _routineOwnerLabel(r.owner));
}

// Escaped text with soft breaks after _ and - and before . so `collect_merged_prs.py` wraps at its joints
// (never inside a `--flag`).
function _routineBreakable(text) {
  return esc(String(text || "")).replace(/([^\s-])([_-])(?=[^\s-])/g, "$1$2<wbr>").replace(/\./g, "<wbr>.");
}

function routinePipelineHtml(r, nowMs = Date.now()) {
  const steps = routinePipelineSteps(r, nowMs);
  return `<ol class="routine-pipe" aria-label="How this routine runs">
    ${steps.map(s => `<li class="routine-step"><span class="routine-step-k">${esc(s.k)}</span><span class="routine-step-v${s.code ? " is-code" : ""}">${_routineBreakable(s.v)}</span></li>`).join("")}
  </ol>`;
}

function _routineCronSub(r) {
  const raw = [r.schedule ? `<code>${esc(r.schedule)}</code>` : "", r.timezone ? esc(r.timezone) : ""].filter(Boolean).join(" · ");
  return raw ? `<span class="routine-fact-sub">${raw}</span>` : "";
}

function routineFactsHtml(r, nowMs = Date.now(), noSchedule = false) {
  const facts = [];
  // On demand: the pipeline's Trigger step already names it, and there is no next run.
  const od = isOnDemandRoutine(r);
  if (r.guard_details) facts.push(["Thresholds & policy", esc(r.guard_details)]);
  if (r.preset && r.kind === "watch") noSchedule = true;
  if (!od && !noSchedule) facts.push(["Schedule", `${esc(routineScheduleHuman(r.schedule, r.timezone, nowMs))}${_routineCronSub(r)}`]);
  const next = _routineTs(r.next_run_at);
  const state = routineState(r);
  if (od) { /* no next run */ } else if (state === "off" || state === "expired") facts.push(["Next run", "—"]);
  else if (next !== null && next > nowMs) facts.push(["Next run", `in ${esc(_routineDuration((next - nowMs) / 1000))}`]);
  const last = _routineTs(r.last_run_at);
  const outcome = routineLastLabel(r, nowMs);
  if (last !== null && last <= nowMs) {
    const ago = `${_routineDuration((nowMs - last) / 1000)} ago`;
    facts.push(["Last run", esc(/^ran /.test(outcome) || !outcome ? ago : `${ago} · ${outcome}`)]);
  } else {
    facts.push(["Last run", esc(outcome || "not run yet")]);
  }
  if (r.expires) facts.push(["Expires", esc(r.expires)]);
  const runner = [r.template ? esc(r.template) : "", Number.isInteger(r.max_minutes) ? `max ${r.max_minutes} min` : ""].filter(Boolean).join(" · ");
  if (runner) facts.push(["Runner", runner]);
  return `<dl class="routine-facts">${facts.map(([k, v]) => `<div class="routine-fact"><dt>${esc(k)}</dt><dd>${v}</dd></div>`).join("")}</dl>`;
}

// Instructions: an eyebrow, then SKILL.md as page prose through Steer's escaped body renderer (the page
// scrolls, never a box inside it), or the watch explainer.
function routineInstructionsHtml(r, st) {
  const head = (path, note = "") => `<h2 class="routine-instr-h"><span class="routine-instr-k">${path ? "Instructions" : "What it checks"}</span>${path ? `<span class="routine-instr-path">${path}</span>` : ""}${note}</h2>`;
  if (r.preset && r.kind === "watch") return `${head("")}<p class="body-p">${esc(r.subtitle)}</p>`;
  if (routineKind(r) === "watch") {
    const script = r.script_name ? `<code>${esc(r.script_name)}</code>` : "Its watch script";
    return `${head("")}
      <div class="routine-md routine-watch-note">
        <p class="body-p">${script} runs on schedule as a plain CLI check — <strong>0 tokens on quiet runs</strong>, no model, no card.</p>
        <p class="body-p">${r.on_change ? "Steer only hears from it when the output changes: that change becomes one event for the workspace." : "Each run that produces output becomes one event for the workspace."}</p>
      </div>`;
  }
  if (r.source === "snapshot") {
    const owner = esc(_routineOwnerLabel(r.owner));
    return `${head("")}
      <div class="routine-md routine-watch-note">
        ${r.summary ? `<p class="body-p">${esc(r.summary)}</p>` : ""}
        <p class="body-p">Its instructions live in ${owner}'s own account; Steer shows the snapshot ${owner} shares.</p>
        ${r.snapshot_stale ? `<p class="body-p"><strong>Snapshot is stale</strong> — times may be out of date.</p>` : ""}
      </div>`;
  }
  const label = `${_routineBreakable(r.skill || "skill")}/<wbr>SKILL.md`;
  if (!st || st.loading) {
    return `${head(label)}
      <div class="routine-md is-loading" aria-busy="true"><span class="routine-skel"></span><span class="routine-skel is-short"></span><span class="routine-skel"></span></div>`;
  }
  if (st.error) {
    return `${head(label)}
      <div class="routine-md is-empty"><p class="body-p">Couldn't load the instructions.</p>
        <button class="tile-steer-btn" type="button" onclick="reloadRoutineInspector()">Retry</button></div>`;
  }
  const d = st.detail || {};
  if (typeof d.skill_markdown !== "string") {
    const why = d.skill_status === "none" ? "No skill is attached to this routine." : "SKILL.md isn't readable on this host.";
    return `${head(label)}
      <div class="routine-md is-empty"><p class="body-p">${why}</p></div>`;
  }
  const render = typeof renderBodyHtml === "function" ? renderBodyHtml : (t => `<p class="body-p">${esc(t)}</p>`);
  return `${head(label, d.skill_truncated ? `<span class="routine-instr-note">first 32 KB</span>` : "")}
    ${d.skill_description ? `<p class="routine-desc">${typeof formatInline === "function" ? formatInline(d.skill_description, null) : esc(d.skill_description)}</p>` : ""}
    <div class="routine-md">${render(d.skill_markdown, null)}</div>`;
}

// Catch Up's Run now is a real catch-up request (cooldown + toast); every other chip only prefills the dock.
function routineChipHtml(c, owner) {
  if (!c.catchup) {
    return `<button class="qsteer-chip" type="button" data-prefill="${esc(c.text)}" onmousedown="event.preventDefault()" onclick="prefillRoutineSteer(this.dataset.prefill)">${esc(c.label)}</button>`;
  }
  const st = typeof catchupStatePwa === "function" ? catchupStatePwa(owner) : { cooling: false };
  return `<button class="qsteer-chip is-run" type="button" id="routineRunNow" data-catchup-owner="${esc(owner)}"${st.cooling ? " disabled" : ""}
    onmousedown="event.preventDefault()" onclick="runRoutineCatchup(event, this.dataset.catchupOwner)">${st.cooling ? esc(st.pending ? st.label : "✓ Requested") : esc(c.label)}</button>`;
}

// Catch Up › Run now: the same POST /api/workspace/<owner>/catchup as every Catch me up button.
async function runRoutineCatchup(ev, owner) {
  const validOwners = Array.isArray(WORKSPACE_LIST) ? WORKSPACE_LIST.map(w => w && w.id).filter(Boolean) : [];
  if (!validOwners.includes(owner) || typeof requestWorkspaceCatchup !== "function") return;
  // The chip itself shows Asking… through the Undo window, then ✓ Requested once sent (catchup.js).
  await requestWorkspaceCatchup(ev, owner);
}

function routineSteerBody(r, text) {
  const tag = r.skill || (routineKind(r) === "watch" ? "watch" : (r.mode || "routine"));
  return `Routine ${r.id} (${tag}): ${text}`;
}

function routineInspectorHtml(r, st, nowMs = Date.now()) {
  const state = routineState(r);
  const owner = _routineOwnerLabel(r.owner);
  const body = r.preset
    ? `<div id="presetInsp">${presetInspectorBodyHtml(r, nowMs)}</div>`
    : `${routinePipelineHtml(r, nowMs)}${routineFactsHtml(r, nowMs)}`;
  return `
    <div class="detail-nav">
      <button class="nav-back" type="button" onclick="closeRoutineInspector()">
        <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg>
        Back
      </button>
      <div class="nav-title"><span>Playbook</span></div>
      <span></span>
    </div>
    <div class="detail-scroll routine-scroll">
      <div class="detail-inner">
        <div class="routine-head">
          <h1 class="routine-h1" id="routineInspectorTitle">${esc(_routineName(r))}</h1>
          <div class="routine-head-meta">
            <span class="routine-owner-pill">${esc(owner)}</span>
            <span class="routine-status is-${ROUTINE_STATE_META[state].level} is-${state}"><span class="tile-dot" aria-hidden="true"></span>${esc(ROUTINE_STATE_META[state].badge)}</span>
            ${isOnDemandRoutine(r) ? routineTriggerBadgeHtml() : ""}${routineKindBadgeHtml(r)}
          </div>
        </div>
        ${body}
        <section class="routine-instr" id="routineInstr">${routineInstructionsHtml(r, st)}</section>
      </div>
    </div>
    ${r.preset ? "" : `<form class="composer-dock routine-dock" onsubmit="submitRoutineSteer(event)" autocomplete="off">
      <div class="qsteer-row routine-chips">${routineChips(r).map(c => routineChipHtml(c, r.owner)).join("")}</div>
      ${composerPillHtml({ id: "routineSteerInput", sendId: "routineSteerSend", max: ROUTINE_STEER_MAX, label: `Steer ${_routineName(r)}`,
        placeholder: `Steer this playbook to ${owner}…`, sendLabel: `Send to ${owner}`, ctx: { label: `Playbook · ${_routineName(r)}` } })}
    </form>`}`;
}

function _routineFromSystem(owner, id) {
  if (owner === PRESET_OWNER) return presetViews().find(p => p.id === id) || null;
  const list = typeof lastSystemData !== "undefined" && lastSystemData && Array.isArray(lastSystemData.routines) ? lastSystemData.routines : [];
  return list.find(r => _routineValid(r) && r.owner === owner && r.id === id) || null;
}

function _renderRoutineInstr() {
  const st = routineInspector;
  const slot = document.getElementById("routineInstr");
  if (st && slot) slot.innerHTML = routineInstructionsHtml(st.routine, st);
}

async function _loadRoutineDetail() {
  const st = routineInspector;
  if (!st || routineKind(st.routine) === "watch" || st.routine.source === "snapshot") return;
  const epoch = st.epoch;
  st.loading = true;
  st.error = false;
  _renderRoutineInstr();
  try {
    const res = await fetch(`/api/routine/${encodeURIComponent(st.routine.owner)}/${encodeURIComponent(st.routine.id)}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const detail = await res.json();
    if (!routineInspector || routineInspector.epoch !== epoch) return;
    st.detail = detail && typeof detail === "object" ? detail : {};
    st.loading = false;
  } catch (_) {
    if (!routineInspector || routineInspector.epoch !== epoch) return;
    st.loading = false;
    st.error = true;
  }
  _renderRoutineInstr();
}

function openRoutineInspector(owner, id) {
  if (!ROUTINE_OWNER_RE.test(String(owner || "")) || !ROUTINE_ID_RE.test(String(id || ""))) return;
  const routine = _routineFromSystem(owner, id);
  const page = document.getElementById("routinePage");
  if (!routine || !page) return;
  routineInspector = { routine, epoch: ++routineInspectorEpoch, loading: routineKind(routine) !== "watch" && routine.source !== "snapshot", error: false, detail: null, sending: false };
  page.innerHTML = routineInspectorHtml(routine, routineInspector);
  initComposerDock(page.querySelector(".composer-dock"), { submit: submitRoutineSteer, enterSends: true });
  page.style.transform = "";
  page.classList.remove("dragging");
  page.classList.add("open");
  page.setAttribute("aria-hidden", "false");
  if (typeof triggerHaptic === "function") triggerHaptic();
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  const back = page.querySelector(".nav-back");
  if (back) try { back.focus({ preventScroll: true }); } catch (_) {}
  _loadRoutineDetail();
}

function reloadRoutineInspector() { _loadRoutineDetail(); }

function closeRoutineInspector({ restoreFocus = true } = {}) {
  const page = document.getElementById("routinePage");
  const st = routineInspector;
  routineInspector = null;
  routineInspectorEpoch++;
  if (page) {
    page.classList.remove("open", "dragging");
    page.style.transform = "";
    page.setAttribute("aria-hidden", "true");
  }
  if (typeof _syncBodyOverflow === "function") _syncBodyOverflow();
  if (restoreFocus && st) {
    const row = document.querySelector(`[data-routine-owner="${CSS.escape(st.routine.owner)}"][data-routine-id="${CSS.escape(st.routine.id)}"]`);
    if (row) try { row.focus({ preventScroll: true }); } catch (_) {}
  }
}

// A chip only fills the input; nothing is sent until the operator submits.
function prefillRoutineSteer(text) {
  const inp = document.getElementById("routineSteerInput");
  if (!inp || !routineInspector) return;
  setComposerText(inp, String(text || "").slice(0, ROUTINE_STEER_MAX));
  if (typeof triggerHaptic === "function") triggerHaptic();
  try { inp.focus({ preventScroll: true }); } catch (_) { inp.focus(); }
  const end = inp.value.length;
  try { inp.setSelectionRange(end, end); } catch (_) {}
}

// Explicit submit only: Brain Dump route (POST /api/dump) with the routine's workspace as owner,
// the same idempotency key + offline outbox as the composer, and a 6s Undo.
async function submitRoutineSteer(ev) {
  if (ev && typeof ev.preventDefault === "function") ev.preventDefault();
  const st = routineInspector;
  const inp = document.getElementById("routineSteerInput");
  if (!st || !inp || st.sending) return;
  const text = inp.value.trim().slice(0, ROUTINE_STEER_MAX);
  if (!text) return;
  const r = st.routine;
  const validOwners = Array.isArray(WORKSPACE_LIST) ? WORKSPACE_LIST.map(w => w && w.id).filter(Boolean) : [];
  if (!validOwners.includes(r.owner)) {
    toast("Unknown workspace for this routine", null, 3500);
    return;
  }
  const owner = _routineOwnerLabel(r.owner);
  const payload = { text: routineSteerBody(r, text), owner: r.owner, delay_seconds: UNDO_WINDOW_SECONDS };
  const reqAuthGen = typeof getOfflineAuthGeneration === "function" ? getOfflineAuthGeneration() : 0;
  const idempotencyKey = typeof makeIdempotencyKey === "function" ? makeIdempotencyKey() : "";
  const btn = document.getElementById("routineSteerSend");
  const stillHere = () => routineInspector === st && inp.isConnected !== false;
  let firstDispatch = null;
  const queueOffline = async () => {
    if (typeof queueOfflineAction !== "function") throw new Error("offline");
    const queued = await queueOfflineAction({
      endpoint: "/api/dump", payload, label: `Steer for ${owner}`, expectedAuthGen: reqAuthGen, idempotency_key: idempotencyKey, first_dispatch_at: firstDispatch,
    });
    if (!queued) return;
    globalThis.noteLinkDown?.();
    if (stillHere()) setComposerText(inp, "");
    toast(`Queued for ${owner} offline`);
  };
  st.sending = true;
  if (btn) btn.disabled = true;
  if (typeof triggerHaptic === "function") triggerHaptic();
  try {
    if (globalThis.linkIsDown?.()) {
      await queueOffline();
      return;
    }
    firstDispatch = Date.now();
    const data = await postDump(payload, [], idempotencyKey);
    if (data && data.status === "held") {
      toast(typeof formatDumpToast === "function" ? formatDumpToast(data) : "Held", null, 6000);
      return;
    }
    if (stillHere()) setComposerText(inp, "");
    const codes = Array.isArray(data && data.undo_codes) ? data.undo_codes.filter(Boolean) : [];
    const token = String((data && data.undo_token) || "");
    if (codes.length && token && typeof showUndoToast === "function") {
      showUndoToast(`Sent to ${owner} ✓`, () => undoServerDump(codes, token, null), UNDO_WINDOW_MS);
    } else {
      toast(`Sent to ${owner} ✓`);
    }
    if (typeof loadState === "function") loadState(true);
  } catch (e) {
    if (typeof isFetchNetworkError === "function" && isFetchNetworkError(e)) {
      await queueOffline();
    } else {
      toast("Error: " + (e && e.message ? e.message : "send failed"), null, 4500);
    }
  } finally {
    st.sending = false;
    if (btn) btn.disabled = false;
  }
}

// ---- D279 Steer presets ------------------------------------------------------------------------
// Three built-in weekly routines. The client can only flip `enabled` or pick one of the server's six slots;
// PUT /api/routine-presets/<id> rejects anything else. Saves are optimistic and roll back on failure.
const PRESET_OWNER = "steer";
const PRESET_ID_RE = /^[a-z0-9][a-z0-9-]{0,47}$/;
const presetPending = new Map();

function presetSlots() { return _rc().presetSlots(typeof lastSystemData !== "undefined" ? lastSystemData : null); }

// A local {enabled?, slot?} patch; a slot also moves the cron + label so every line reads true at once.
function _presetWith(p, patch) {
  const out = { ...p, ...patch };
  const s = patch.slot && presetSlots().find(x => x.id === patch.slot);
  if (s) Object.assign(out, { schedule: s.cron, slot_label: s.label });
  if ("enabled" in patch && patch.enabled !== p.enabled) Object.assign(out, { status: patch.enabled ? "scheduled" : "disabled", next_run_at: null });
  return out;
}

function presetViews(data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const list = data && Array.isArray(data.routine_presets) ? data.routine_presets : [];
  return list.filter(p => p && PRESET_ID_RE.test(String(p.id || "")) && p.owner === PRESET_OWNER)
    .map(p => (presetPending.has(p.id) ? _presetWith(p, presetPending.get(p.id)) : p));
}

// "Weekly · Sun 6:00 PM PT" or "Off · would run Mon 8:00 AM PT".
function presetWhenLine(p, nowMs) { return _rc().presetWhenLine(p, nowMs); }

// The live status line; when the next run would act, its lead clause is bold.
function presetStatusHtml(p) {
  const line = String(p.status_line || "");
  const cut = line.indexOf(" · ");
  return p.would_skip === false && cut > 0 ? `<strong>${esc(line.slice(0, cut))}</strong> · ${esc(line.slice(cut + 3))}` : esc(line);
}

// The live status line stays in the Inspector; a row is its name, when it runs and the switch.
function presetRowHtml(p, nowMs = Date.now()) {
  const on = p.enabled === true;
  const care = routineState(p) === "care";
  return `<div class="preset-row${on ? "" : " is-off"}${care ? " is-warn" : ""}" data-preset-id="${esc(p.id)}" onclick="openPresetInspector(this.dataset.presetId)">
    <button class="preset-main" type="button" data-routine-owner="${PRESET_OWNER}" data-routine-id="${esc(p.id)}">
      <span class="preset-title">${esc(p.title)}</span>
      <span class="preset-when">${care ? `<strong>${esc(_rc().playbookRowLine(p, nowMs).last)}</strong> · ` : ""}${esc(_rc().presetRowLine(p, nowMs))}</span>
    </button>
    <button class="set-switch preset-switch" type="button" role="switch" aria-checked="${on}" aria-label="${esc(p.title)}"
      ${p.read_only ? "disabled" : ""} aria-disabled="${p.read_only || presetPending.has(p.id)}" data-preset-id="${esc(p.id)}"
      onclick="event.stopPropagation(); togglePreset(this.dataset.presetId)"><span class="set-switch-knob"></span></button>
  </div>`;
}

const PRESET_FOLD_KEY = "pb-built-in:steer";

function presetFaceHtml(list, open) {
  const { line, level } = _rc().presetGroupLine(list);
  return playbookFaceHtml({ key: PRESET_FOLD_KEY, open, level, name: "Built-in playbooks", line, bodyId: "presetList",
    nameHtml: `<span class="routine-group-name">Built-in playbooks</span>` });
}

// Steer's own optional playbooks: folded to one line, apart from the workspaces' own. One that needs a look stays out.
function presetSectionHtml(data, nowMs = Date.now()) {
  const list = presetViews(data);
  if (!list.length) return "";
  const open = openSystemTiles.has(PRESET_FOLD_KEY);
  const rows = _rc().playbookRowsShown(list, open);
  return `<div class="preset-sec preset-list"><div id="presetFace">${presetFaceHtml(list, open)}</div>${rows.length ? `<div class="preset-rows" id="presetList">${rows.map(p => presetRowHtml(p, nowMs)).join("")}</div>` : ""}</div>`;
}

function presetInspectorBodyHtml(r, nowMs = Date.now()) {
  const opts = presetSlots().map(s => `<option value="${esc(s.id)}"${s.id === r.slot ? " selected" : ""}>${esc(s.label)}</option>`).join("");
  if (r.kind === "watch") return `<p class="preset-insp-status">${presetStatusHtml(r)}</p>${routinePipelineHtml(r, nowMs)}${routineFactsHtml(r, nowMs)}`;
  return `<p class="preset-insp-status">${presetStatusHtml(r)}</p>
    ${routinePipelineHtml(r, nowMs)}
    <div class="preset-sched">
      <label class="preset-sched-k" for="presetSlot">Schedule</label>
      <div class="preset-sched-v"><select class="set-hour preset-slot" id="presetSlot" data-preset-id="${esc(r.id)}"${presetPending.has(r.id) ? " disabled" : ""}
        onchange="changePresetSlot(this.dataset.presetId, this.value)">${opts}</select>${_routineCronSub(r)}</div>
    </div>
    ${routineFactsHtml(r, nowMs, true)}`;
}

function openPresetInspector(id) { openRoutineInspector(PRESET_OWNER, id); }

// Re-render the list (keeping focus on the switch that had it) and an open preset inspector.
function _renderPresets() {
  const list = typeof document !== "undefined" ? document.getElementById("presetList") : null;
  const open = openSystemTiles.has(PRESET_FOLD_KEY);
  const face = typeof document !== "undefined" ? document.getElementById("presetFace") : null;
  if (face) face.innerHTML = presetFaceHtml(presetViews(), open);
  if (list) {
    const a = document.activeElement;
    const focusId = a && a.classList && a.classList.contains("preset-switch") ? a.dataset.presetId : "";
    list.innerHTML = _rc().playbookRowsShown(presetViews(), open).map(p => presetRowHtml(p)).join("");
    const sw = focusId && list.querySelector(`.preset-switch[data-preset-id="${CSS.escape(focusId)}"]`);
    if (sw) try { sw.focus({ preventScroll: true }); } catch (_) {}
  }
  const st = routineInspector;
  const slot = typeof document !== "undefined" ? document.getElementById("presetInsp") : null;
  const fresh = st && st.routine.preset ? presetViews().find(p => p.id === st.routine.id) : null;
  if (fresh) {
    st.routine = fresh;
    if (slot) slot.innerHTML = presetInspectorBodyHtml(fresh);
  }
}

function _presetIdemKey() {
  return typeof makeIdempotencyKey === "function" ? makeIdempotencyKey() : `p${Date.now()}${Math.random().toString(36).slice(2, 10)}`;
}

// One optimistic PUT; on failure the local patch drops (rollback) and a toast says why. Resolves true on save.
async function savePreset(id, patch) {
  const p = presetViews().find(x => x.id === id);
  if (!p || presetPending.has(id)) return false;
  presetPending.set(id, patch);
  _renderPresets();
  try {
    const res = await fetch(`/api/routine-presets/${encodeURIComponent(id)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json", "Idempotency-Key": _presetIdemKey() },
      body: JSON.stringify(patch),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !Array.isArray(data.presets)) throw new Error(data.error || `HTTP ${res.status}`);
    if (typeof lastSystemData !== "undefined" && lastSystemData) {
      lastSystemData.routine_presets = data.presets;
      if (Array.isArray(data.slots)) lastSystemData.routine_preset_slots = data.slots;
    }
    return true;
  } catch (e) {
    toast(`${p.title} not saved: ${e && e.message ? e.message : "try again"}`, null, 4000);
    return false;
  } finally {
    presetPending.delete(id);
    _renderPresets();
  }
}

async function togglePreset(id) {
  const p = presetViews().find(x => x.id === id);
  if (!p || presetPending.has(id)) return;
  const next = p.enabled !== true;
  if (typeof triggerHaptic === "function") triggerHaptic();
  if (!(await savePreset(id, { enabled: next }))) return;
  const msg = next ? `${p.title} on · ${presetWhenLine({ ...p, enabled: true }).replace(/^\w+ · /, "")}` : `${p.title} off`;
  if (typeof showUndoToast === "function") showUndoToast(msg, () => savePreset(id, { enabled: !next }), UNDO_WINDOW_MS);
  else toast(msg);
}

async function changePresetSlot(id, slot) {
  const p = presetViews().find(x => x.id === id);
  if (!p || p.slot === slot || !presetSlots().some(s => s.id === slot)) return;
  if (typeof triggerHaptic === "function") triggerHaptic();
  if (await savePreset(id, { slot })) {
    const now = presetViews().find(x => x.id === id) || p;
    toast(`${p.title} · ${presetWhenLine(now).replace(/^\w+ · (would run )?/, "")}`);
  }
  // Disabling the select mid-save drops keyboard focus; hand it back.
  const sel = document.getElementById("presetSlot");
  if (sel) try { sel.focus({ preventScroll: true }); } catch (_) {}
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("keydown", ev => {
    if (ev.key !== "Escape" || !routineInspector) return;
    const page = document.getElementById("routinePage");
    if (!page || !page.classList.contains("open")) return;
    ev.preventDefault();
    closeRoutineInspector();
  });
}
