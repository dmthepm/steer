// Playbooks on Machine, at parity with the PWA (static/js/playbooks.js, routines.js):
//
//   Workspace      — /api/system routines[] (or routine_groups[]) as one hairline list: a line per workspace
//   playbooks        (steer_core playbookGroupLine) that opens to its playbooks, on-demand first. A folded
//                    workspace still shows any playbook that needs a look. Older servers without either keep
//                    the Routines tile grid in system.js.
//   Built-in       — /api/system routine_presets[] (owner "steer") in their own folded card below: name, when
//   playbooks        it runs, and an On / Off switch. A switch or slot pick saves optimistically through
//                    PUT /api/routine-presets/<id> (fresh Idempotency-Key), rolls back on failure and offers
//                    the universal 12s Undo.
//   Inspector      — one playbook in place of the Playbooks view: header bar (Back, title, owner pill,
//                    status dot, On demand badge or preset switch), quick-steer chips, a vertical
//                    pipeline rail (Trigger or Schedule first), hairline facts and the skill's SKILL.md
//                    as unboxed page prose, inside the 760px measure. An on-demand Catch Up's Run now
//                    asks the workspace for its catch-up (the one Catch me up; its cooldown applies).
//
// render() stays pure: GET /api/routine/<owner>/<id> starts from the row's click handler only, and
// every PUT from a switch, slot or Undo handler. Quick-steer chips reuse the same-owner-only routine
// prefill flow (normalizeTileAction -> Quick Dump -> planComposerPrefill), so a chip never touches a
// foreign or unset draft.

import { div } from "gpui-kit";
import { h_flex, v_flex } from "gpui-base";
import { isRoutineRef, newIdempotencyKey, PRESET_ID_RE, ROUTINE_ID_RE, ROUTINE_OWNER_RE } from "./api.js";
import { detailInsetPx } from "./cards.js";
import {
  CATCHUP_PLAYBOOK_ID,
  ROUTINE_KIND_LABELS,
  catchupButtonState,
  isOnDemandRoutine as isOnDemand,
  normalizeTileAction,
  parseContextBlocks,
  playbookFold,
  playbookGroupLine,
  playbookRowLine,
  playbookRowsShown,
  presetSlots,
  presetGroupLine,
  presetRowLine,
  routineChips,
  routineDuration,
  routineKind,
  routinePipelineSteps as coreRoutinePipelineSteps,
  routineLastLabel,
  routineScheduleHuman,
  routineState,
  routineTitle,
  routineTriggerLabel,
  routineTs as isoMs,
} from "./steer_core.js";
import { actionButton, iconEl, ownerBadge, pill, semanticColors, squareDot, tint, typeScale, workspaceLabel } from "./ui.js";
import { renderAuditButton } from "./prompts.js";
import { makeUndoEntry, runUndo } from "./undo.js";

export const PRESET_OWNER = "steer";
const MAX_ROUTINE_ROWS = 128;
const MAX_PROSE_BLOCKS = 240;
const MAX_CODE_LINES = 80;
export const ON_DEMAND_LABEL = "On demand";

// ---- Pure helpers ------------------------------------------------------------------------------

export function routineName(r) {
  return typeof r?.title === "string" && r.title.trim() ? r.title.trim().slice(0, 96) : routineTitle(r?.id);
}

/** Status dot + badge: ok (violet data ink), warn (amber), paused (hollow muted ring). */
export const ROUTINE_STATE_META = Object.freeze({
  ok: Object.freeze({ dot: "ok", badge: "Active" }),
  running: Object.freeze({ dot: "ok", badge: "Running" }),
  care: Object.freeze({ dot: "warn", badge: "Needs care" }),
  off: Object.freeze({ dot: "paused", badge: "Off" }),
  expired: Object.freeze({ dot: "paused", badge: "Expired" }),
});

function validRoutine(r) {
  return Boolean(r && typeof r === "object" && !Array.isArray(r) && isRoutineRef(String(r.owner || ""), String(r.id || "")));
}

/**
 * Workspace routines from /api/system: `routines[]`, or the grouped `routine_groups[{ owner, routines }]`
 * shape. Null when the server sends neither (older servers keep the Routines tile grid).
 */
export function systemRoutines(data) {
  if (!data || typeof data !== "object") return null;
  let raw = null;
  if (Array.isArray(data.routines)) raw = data.routines;
  else if (Array.isArray(data.routine_groups)) {
    raw = [];
    for (const g of data.routine_groups) {
      if (!g || typeof g !== "object" || !Array.isArray(g.routines)) continue;
      for (const r of g.routines) raw.push(r && typeof r === "object" && !r.owner ? { ...r, owner: g.owner } : r);
    }
  }
  if (!raw) return null;
  return raw.slice(0, MAX_ROUTINE_ROWS).filter((r) => validRoutine(r) && r.owner !== PRESET_OWNER);
}

/** A local {enabled?, slot?} patch; a slot also moves the cron + label so every line reads true at once. */
export function presetWith(p, patch, slots = []) {
  const out = { ...p, ...patch };
  const s = patch.slot ? slots.find((x) => x.id === patch.slot) : null;
  if (s) Object.assign(out, { schedule: s.cron, slot_label: s.label });
  if ("enabled" in patch && patch.enabled !== p.enabled) {
    Object.assign(out, { status: patch.enabled ? "scheduled" : "disabled", next_run_at: null });
  }
  return out;
}

/** Valid presets with any in-flight optimistic patch applied. */
export function presetViews(data, pending = null) {
  const list = data && Array.isArray(data.routine_presets) ? data.routine_presets : [];
  const slots = presetSlots(data);
  return list
    .filter((p) => p && typeof p === "object" && p.owner === PRESET_OWNER && PRESET_ID_RE.test(String(p.id || "")))
    .map((p) => ({ ...p, preset: true }))
    .map((p) => (pending && pending.has(p.id) ? presetWith(p, pending.get(p.id), slots) : p));
}

/** One routine by exact (owner, id): a preset for owner "steer", else a workspace routine. */
export function findSystemRoutine(data, pending, owner, id) {
  if (!isRoutineRef(owner, id)) return null;
  if (owner === PRESET_OWNER) return presetViews(data, pending).find((p) => p.id === id) || null;
  return (systemRoutines(data) || []).find((r) => r.owner === owner && r.id === id) || null;
}

/** Vertical pipeline: schedule -> preflight -> skill -> delivery (watches: schedule -> CLI -> event). */
export function routinePipelineSteps(r, nowMs = Date.now(), workspaces = []) {
  return coreRoutinePipelineSteps(r, nowMs, workspaceLabel(r.owner, workspaces));
}

/** Hairline facts: Cadence, Schedule, Next run, Runner, Last run, Expires, Delivery. */
export function routineFacts(r, nowMs = Date.now(), workspaces = []) {
  const kind = routineKind(r);
  const state = routineState(r);
  const facts = [];
  if (isOnDemand(r) && !r.preset) {
    // On demand: no schedule, no next run; the trigger says what starts it.
    facts.push({ id: "trigger", k: "Trigger", v: routineTriggerLabel(r), sub: ON_DEMAND_LABEL });
  } else {
    pushScheduleFacts(facts, r, state, nowMs);
  }
  if (r.guard_details) facts.push({ id: "guard", k: "Guard", v: r.guard_details });
  const runner = [ROUTINE_KIND_LABELS[kind], r.template ? String(r.template) : "", Number.isInteger(r.max_minutes) ? `max ${r.max_minutes} min` : ""].filter(Boolean).join(" · ");
  facts.push({ id: "runner", k: "Runner", v: runner });
  const last = isoMs(r.last_run_at);
  const outcome = routineLastLabel(r, nowMs);
  if (last !== null && last <= nowMs) {
    const ago = `${routineDuration((nowMs - last) / 1000)} ago`;
    facts.push({ id: "last", k: "Last run", v: /^ran /.test(outcome) || !outcome ? ago : `${ago} · ${outcome}` });
  } else {
    facts.push({ id: "last", k: "Last run", v: outcome || "not run yet" });
  }
  if (r.expires) facts.push({ id: "expires", k: "Expires", v: String(r.expires) });
  const delivery = kind === "watch"
    ? (r.on_change ? "One event when the output changes" : "One event per run with output")
    : (r.preset ? "At most 1 Steer card per run" : `Steer card to ${workspaceLabel(r.owner, workspaces)}`);
  facts.push({ id: "delivery", k: "Delivery", v: delivery });
  return facts;
}

function pushScheduleFacts(facts, r, state, nowMs) {
  facts.push({ id: "cadence", k: "Cadence", v: r.preset ? String(r.cadence || "Weekly") : routineScheduleHuman(r.schedule, r.timezone, nowMs) });
  const cron = [r.schedule ? String(r.schedule) : "", r.timezone ? String(r.timezone) : ""].filter(Boolean).join(" · ");
  const next = isoMs(r.next_run_at);
  const nextLine = state === "off" || state === "expired" ? "No next run" : (next !== null && next > nowMs ? `Next in ${routineDuration((next - nowMs) / 1000)}` : "");
  facts.push({
    id: "schedule",
    k: "Schedule",
    v: r.preset ? String(r.slot_label || "—") : (r.schedule ? routineScheduleHuman(r.schedule, r.timezone, nowMs) : "On demand"),
    sub: [nextLine, cron].filter(Boolean).join(" · "),
    slots: Boolean(r.preset && r.kind !== "watch"),
  });
}

/**
 * Quick-steer chips (workspace playbooks only): each one pre-fills Quick Dump, except an on-demand
 * Catch Up's Run now (`catchup: true`), which asks the workspace for its catch-up directly. On-demand
 * playbooks have no schedule, so they offer Add a source instead of Change time.
 */
/** Same "Routine <id> (<tag>): " prefix as the server's tile action, so the Dump composer treats it alike. */
export function routineSteerPrefill(r, text) {
  const tag = r.skill || (routineKind(r) === "watch" ? "watch" : (r.mode || "routine"));
  return `Routine ${r.id} (${tag}): ${String(text || "")}`;
}

/** The validated Quick Dump seed for a chip, or null (unsafe owner / id -> no chip). */
export function routineSteerAction(r, text) {
  if (!r || r.preset || !ROUTINE_ID_RE.test(String(r.id || "")) || !ROUTINE_OWNER_RE.test(String(r.owner || ""))) return null;
  return normalizeTileAction({ kind: "steer", owner: r.owner, prefill: routineSteerPrefill(r, text) });
}

// ---- Handlers (never called from render) -------------------------------------------------------

function clientOf(v) {
  return typeof v?.client === "function" ? v.client() : null;
}

/** The inspected routine as the latest /api/system payload has it (falls back to the snapshot). */
export function inspectorRoutine(v) {
  const st = v.system.inspector;
  if (!st) return null;
  return findSystemRoutine(v.system.data, v.system.presetPending, st.owner, st.id) || st.routine;
}

/** Row click: open the inspector and fetch GET /api/routine/<owner>/<id> (watches and HS431 snapshot rows carry no SKILL.md). */
export function openRoutineInspector(v, owner, id, cx) {
  const s = v.system;
  const routine = findSystemRoutine(s.data, s.presetPending, owner, id);
  if (!routine) return false;
  s.inspector = { owner, id, seq: ++s.inspectorSeq, routine, loading: false, error: "", detail: null };
  cx.notify();
  loadRoutineDetail(v, cx);
  return true;
}

export function closeRoutineInspector(v, cx) {
  const s = v.system;
  if (!s.inspector) return false;
  s.inspector = null;
  s.inspectorSeq += 1;
  cx.notify();
  return true;
}

export function loadRoutineDetail(v, cx) {
  const st = v.system.inspector;
  if (!st || routineKind(st.routine) === "watch" || st.routine.source === "snapshot") return false;
  const api = clientOf(v);
  if (!api) {
    st.error = "Not connected to Steer.";
    cx.notify();
    return false;
  }
  const seq = st.seq;
  st.loading = true;
  st.error = "";
  cx.notify();
  cx.spawn(async (cx) => {
    const current = () => {
      const cur = v.system.inspector;
      return !v.closed && cur && cur.seq === seq ? cur : null;
    };
    try {
      const detail = await api.getRoutineDetail(st.owner, st.id);
      const cur = current();
      if (!cur) return;
      cur.detail = detail && typeof detail === "object" && !Array.isArray(detail) ? detail : {};
      cur.loading = false;
    } catch (err) {
      const cur = current();
      if (!cur) return;
      cur.loading = false;
      cur.error = "Couldn't load the instructions.";
      if (err?.isAuth && typeof v.handleMutationError === "function") v.handleMutationError(err, cur.error, cx);
    } finally {
      if (current()) cx.notify();
    }
  });
  return true;
}

/** Adopt the PUT response's preset list; a System poll that started earlier will not overwrite it. */
export function applyPresetResponse(s, data) {
  if (!data || !Array.isArray(data.presets)) throw new Error("unexpected response");
  const base = s.data && typeof s.data === "object" ? s.data : {};
  s.data = {
    ...base,
    routine_presets: data.presets,
    routine_preset_slots: Array.isArray(data.slots) ? data.slots : base.routine_preset_slots,
  };
  s.presetsSeq = s.seq;
}

function presetError(v, err, title, cx) {
  if (err?.isAuth && typeof v.handleMutationError === "function") {
    v.handleMutationError(err, `${title} not saved.`, cx);
    return;
  }
  v.error = `${title} not saved: ${err?.message || "try again"}`;
}

/**
 * One optimistic preset PUT: the patch shows at once, the server's list replaces it on success, and a
 * failure drops it again (rollback) with the reason in the error bar. `undoable` offers the 12s Undo
 * with the previous values. Returns false when nothing was sent.
 */
export function savePreset(v, id, patch, cx, { undoable = true, label = "" } = {}) {
  const s = v.system;
  const api = clientOf(v);
  const p = presetViews(s.data, s.presetPending).find((x) => x.id === id);
  if (!api || !p || s.presetPending.has(id)) return false;
  const prev = {};
  for (const k of Object.keys(patch)) prev[k] = p[k];
  s.presetPending.set(id, patch);
  cx.notify();
  cx.spawn(async (cx) => {
    try {
      const data = await api.putRoutinePreset(id, patch, newIdempotencyKey());
      if (v.closed) return;
      applyPresetResponse(s, data);
      s.presetPending.delete(id);
      const entry = undoable ? makeUndoEntry("preset", { presetId: id, patch: prev, label }) : null;
      if (entry && typeof v.showUndo === "function") v.showUndo(entry, cx);
    } catch (err) {
      if (v.closed) return;
      s.presetPending.delete(id);
      presetError(v, err, routineName(p), cx);
    } finally {
      if (!v.closed) cx.notify();
    }
  });
  return true;
}

export function togglePreset(v, id, cx) {
  const s = v.system;
  const p = presetViews(s.data, s.presetPending).find((x) => x.id === id);
  if (!p || s.presetPending.has(id)) return false;
  const next = p.enabled !== true;
  const label = next ? `${routineName(p)} on · ${p.slot_label || "Weekly"}` : `${routineName(p)} off`;
  return savePreset(v, id, { enabled: next }, cx, { label });
}

export function changePresetSlot(v, id, slot, cx) {
  const s = v.system;
  const p = presetViews(s.data, s.presetPending).find((x) => x.id === id);
  const target = presetSlots(s.data).find((x) => x.id === slot);
  if (!p || !target || p.slot === slot || s.presetPending.has(id)) return false;
  return savePreset(v, id, { slot }, cx, { label: `${routineName(p)} · ${target.label}` });
}

/** Undo for a preset entry: the previous values go out optimistically too, through runUndo. */
export function undoPreset(v, entry, cx) {
  const s = v.system;
  const api = clientOf(v);
  if (!api || !entry || entry.kind !== "preset" || s.presetPending.has(entry.presetId)) return false;
  const title = routineName(presetViews(s.data).find((x) => x.id === entry.presetId) || { id: entry.presetId });
  s.presetPending.set(entry.presetId, entry.patch);
  cx.notify();
  cx.spawn(async (cx) => {
    try {
      const res = await runUndo(api, entry);
      if (v.closed) return;
      applyPresetResponse(s, res.data);
      v.poller?.announceChange?.();
    } catch (err) {
      if (v.closed) return;
      presetError(v, err, title, cx);
    } finally {
      if (!v.closed) {
        s.presetPending.delete(entry.presetId);
        cx.notify();
      }
    }
  });
  return true;
}

/**
 * Run now on an on-demand Catch Up: the one Catch me up request in Herdr (cooldown, busy
 * guard and notification live in main.js requestWorkspaceCatchup). False while cooling down.
 */
export function runCatchupPlaybook(v, r, cx) {
  if (!r || r.preset || r.source === "snapshot" || !isOnDemand(r) || r.id !== CATCHUP_PLAYBOOK_ID || !ROUTINE_OWNER_RE.test(String(r.owner || ""))) return false;
  if (catchupButtonState(r.owner, v.catchupCooldowns).cooling || v.catchupBusy || typeof v.requestWorkspaceCatchup !== "function") return false;
  v.requestWorkspaceCatchup(r.owner, cx);
  return true;
}

/** Chip click: the existing same-owner-only routine prefill flow (Quick Dump validates the owner). */
export function steerRoutine(v, r, text) {
  const act = routineSteerAction(r, text);
  if (!act || typeof v?.openDumpDialog !== "function") return false;
  v.openDumpDialog({ owner: act.owner, prefill: act.prefill });
  return true;
}

// ---- Rendering ---------------------------------------------------------------------------------

/** level: warn (amber) · unknown (a hollow ring: off) · ok (violet data ink). */
function levelDot(t, sc, level) {
  const dot = div().size(7).rounded(999).flex_none();
  if (level === "warn") return dot.bg(sc.alertWatch);
  if (level === "unknown") return dot.border_1().border_color(t.dim || t.muted);
  return dot.bg(sc.rec);
}

function stateDot(t, sc, r) {
  const { dot } = ROUTINE_STATE_META[routineState(r)];
  return levelDot(t, sc, dot === "paused" ? "unknown" : dot);
}

function eyebrow(t, label, right = "") {
  const ts = typeScale();
  return h_flex()
    .gap(8)
    .items_center()
    .min_w(0)
    .child(typeof label === "string" ? div().text_size(ts.pill).font_semibold().text_color(t.muted).child(label) : label)
    .when(Boolean(right), (row) => row.child(div().text_size(ts.pill).text_color(t.dim || t.muted).truncate().child(right)));
}

/** On / Off switch: Dither ink. On = violet dot + foreground ink, Off = hollow ring on a muted surface. */
export function renderPresetToggle(v, t, sc, p, id) {
  const ts = typeScale();
  const on = p.enabled === true;
  const busy = p.read_only || v.system.presetPending.has(p.id);
  const dot = on ? div().size(7).rounded(999).flex_none().bg(sc.rec) : div().size(7).rounded(999).flex_none().border_1().border_color(t.muted);
  let el = h_flex()
    .id(id)
    .flex_none()
    .min_h(28)
    .min_w(60)
    .px(12)
    .gap(8)
    .items_center()
    .justify_center()
    .rounded(999)
    .bg(on ? tint(t.foreground, "14") : tint(t.muted, "14"))
    .cursor_pointer();
  if (busy) {
    el = el.opacity(0.55);
  } else {
    el = el.hover((st) => st.bg(on ? tint(t.foreground, "24") : tint(t.muted, "24"))).on_click((_e, cx) => {
      if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
      togglePreset(v, p.id, cx);
    });
  }
  return el.child(dot).child(div().text_size(ts.sub).font_semibold().text_color(on ? t.foreground : t.muted).child(on ? "On" : "Off"));
}

function hairlineCard(t, id) {
  return v_flex().id(id).w_full().rounded(10).bg(t.background).border_1().border_color(t.border);
}

/** A row inside a fold: indented under its face, always below a hairline. */
function hairlineRow(t, id) {
  return h_flex()
    .id(id)
    .w_full()
    .pl(32)
    .pr(12)
    .py(8)
    .gap(12)
    .items_center()
    .cursor_pointer()
    .hover((st) => st.bg(t.hover || t.raised))
    .border_t(1)
    .border_color(t.border);
}

const PRESET_FOLD_KEY = "pb-built-in:steer";

/** One fold line, shared by the workspaces and the built-in playbooks: dot, name, chevron, then the summary. */
function foldFace(v, t, sc, { id, key, open, level, label, line }) {
  const ts = typeScale();
  const toggle = (cx) => {
    if (v.system.openTiles.has(key)) v.system.openTiles.delete(key);
    else v.system.openTiles.add(key);
    cx.notify();
  };
  return h_flex()
    .id(id)
    .w_full()
    .min_h(44)
    .px(12)
    .py(6)
    .gap(12)
    .items_center()
    .cursor_pointer()
    .hover((st) => st.bg(t.hover || t.raised))
    .on_click((_e, cx) => toggle(cx))
    .child(levelDot(t, sc, level))
    .child(
      v_flex()
        .flex_1()
        .min_w(0)
        .gap(2)
        .child(h_flex().min_w(0).child(label))
        .child(div().text_size(ts.sub).text_color(level === "warn" ? sc.alertWatch : t.muted).truncate().child(line)),
    )
    .child(iconEl(open ? "chevron-down" : "chevron-right", 12, t.muted));
}

/** Steer's own optional playbooks, folded to one line under the workspaces; one that needs a look stays out. */
function renderPresetSection(v, t, sc, presets, nowMs) {
  const ts = typeScale();
  const open = v.system.openTiles.has(PRESET_FOLD_KEY);
  const { line, level } = presetGroupLine(presets);
  return hairlineCard(t, "sys-presets")
    .child(foldFace(v, t, sc, {
      id: "sys-presets-face",
      key: PRESET_FOLD_KEY,
      open,
      level,
      label: div().text_size(ts.cardTitle).font_semibold().text_color(t.foreground).truncate().child("Built-in playbooks"),
      line,
    }))
    .children(playbookRowsShown(presets, open).map((p) => {
      const warn = routineState(p) === "care";
      const when = `${warn ? `${playbookRowLine(p, nowMs).last} · ` : ""}${presetRowLine(p, nowMs)}`;
      return hairlineRow(t, `sys-preset-${p.id}`)
        .on_click((_e, cx) => openRoutineInspector(v, PRESET_OWNER, p.id, cx))
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(2)
            .child(div().text_size(ts.body).font_semibold().text_color(p.enabled === true ? t.foreground : t.muted).truncate().child(routineName(p)))
            .child(div().text_size(ts.sub).text_color(warn ? sc.alertWatch : t.muted).truncate().child(when)),
        )
        .child(renderPresetToggle(v, t, sc, p, `sys-preset-toggle-${p.id}`));
    }));
}

/** `On demand` badge: violet ink on a violet tint (borderless, so a row never nests a second box). */
export function onDemandBadge(t, sc, id = null) {
  const el = pill(t, ON_DEMAND_LABEL, { fg: sc.rec, bg: tint(sc.rec, "1c") }).flex_none();
  return id ? el.id(id) : el;
}

function renderPlaybookGroup(v, t, sc, g, idx, filter, nowMs) {
  const ts = typeScale();
  const { key, open } = playbookFold(v.system.openTiles, g.owner, filter);
  const { line, level } = playbookGroupLine(g.rows, nowMs);
  return v_flex()
    .id(`sys-routine-group-${g.owner}`)
    .w_full()
    .when(idx > 0, (el) => el.border_t(1).border_color(t.border))
    .child(foldFace(v, t, sc, {
      id: `sys-routine-face-${g.owner}`,
      key,
      open,
      level,
      label: ownerBadge(t, g.owner, v.workspaces || [], { size: ts.cardTitle, color: t.foreground }),
      line,
    }))
    .children(playbookRowsShown(g.rows, open).map((r) => {
      const care = routineState(r) === "care";
      const { when, last } = playbookRowLine(r, nowMs);
      const audit = care ? renderAuditButton(v, t, "routine", r.id, `sys-routine-${r.owner}-${r.id}`) : null;
      return hairlineRow(t, `sys-routine-${r.owner}-${r.id}`)
        .on_click((_e, cx) => openRoutineInspector(v, r.owner, r.id, cx))
        .child(stateDot(t, sc, r))
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(2)
            .child(div().min_w(0).text_size(ts.body).font_semibold().text_color(routineState(r) === "off" ? t.muted : t.foreground).truncate().child(routineName(r)))
            .child(
              h_flex()
                .gap(8)
                .items_center()
                .min_w(0)
                .child(div().flex_1().min_w(0).text_size(ts.sub).text_color(t.muted).truncate().child(when))
                .when(Boolean(last), (row) => row.child(div().flex_none().text_size(ts.sub).text_color(care ? sc.alertWatch : t.muted).child(last))),
            )
            // A routine needing care offers one calm fix button (slug-validated id; stops propagation).
            .when(Boolean(audit), (col) => col.child(h_flex().pt(4).min_w(0).child(audit))),
        )
        .child(iconEl("chevron-right", 12, t.muted));
    }));
}

/**
 * The Playbooks body: one hairline list with a line per workspace (steer_core playbookGroups, already filtered)
 * that opens to its playbooks, then Steer's built-in playbooks behind their own fold.
 */
export function renderPlaybookRows(v, t, sc, { presets = [], groups = [], filter = null, nowMs = Date.now() } = {}) {
  const out = [];
  if (groups.length) out.push(hairlineCard(t, "sys-routine-list").children(groups.map((g, i) => renderPlaybookGroup(v, t, sc, g, i, filter, nowMs))));
  if (presets.length) out.push(renderPresetSection(v, t, sc, presets, nowMs));
  return v_flex().id("sys-routines").w_full().gap(12).children(out);
}

function renderHeader(v, t, sc, r) {
  const ts = typeScale();
  const state = routineState(r);
  const meta = ROUTINE_STATE_META[state];
  const tone = meta.dot === "warn" ? sc.alertWatch : (meta.dot === "ok" ? t.foreground : t.muted);
  const owner = r.preset ? "Built-in playbook" : workspaceLabel(r.owner, v.workspaces || []);
  const bar = h_flex()
    .id("sys-routine-insp-bar")
    .w_full()
    .gap(8)
    .items_center()
    .child(actionButton(t, {
      id: "sys-routine-insp-back",
      label: "← Back",
      variant: "subtle",
      onClick: (_e, cx) => closeRoutineInspector(v, cx),
    }))
    .child(div().flex_1().min_w(0).text_size(ts.sub).text_color(t.muted).truncate().child(r.preset ? "Built-in playbook" : "Playbook"));
  if (r.preset) bar.child(renderPresetToggle(v, t, sc, r, "sys-routine-insp-toggle"));
  return v_flex()
    .w_full()
    .gap(8)
    .child(bar)
    .child(div().id("sys-routine-insp-title").text_size(ts.title).font_bold().text_color(t.foreground).child(routineName(r)))
    .child(
      h_flex()
        .id("sys-routine-insp-meta")
        .flex_wrap()
        .gap(8)
        .items_center()
        .child(pill(t, owner, { fg: t.foreground, bg: t.raised }))
        .child(
          h_flex()
            .id("sys-routine-insp-status")
            .gap(8)
            .items_center()
            .child(stateDot(t, sc, r))
            .child(div().text_size(ts.sub).font_semibold().text_color(tone).child(meta.badge)),
        )
        .when(isOnDemand(r) && !r.preset, (row) => row.child(onDemandBadge(t, sc, "sys-routine-insp-on-demand")))
        .child(div().text_size(ts.pill).text_color(t.dim || t.muted).child(ROUTINE_KIND_LABELS[routineKind(r)])),
    );
}

function renderChips(v, t, r) {
  const ts = typeScale();
  const chips = routineChips(r).filter((c) => c.catchup || routineSteerAction(r, c.text));
  if (!chips.length) return null;
  const owner = workspaceLabel(r.owner, v.workspaces || []);
  const catchup = chips.some((c) => c.catchup);
  return v_flex()
    .id("sys-routine-insp-steer")
    .w_full()
    .gap(8)
    .child(
      h_flex()
        .flex_wrap()
        .gap(8)
        .children(chips.map((c) => {
          if (c.catchup) {
            // Run now = the Catch me up request itself (per-workspace cooldown + busy state).
            const st = catchupButtonState(r.owner, v.catchupCooldowns);
            const busy = v.catchupBusy === r.owner;
            return actionButton(t, {
              id: `sys-routine-chip-${c.id}`,
              label: busy ? "Requesting…" : (st.cooling ? st.label : c.label),
              variant: "secondary",
              disabled: st.cooling || Boolean(v.catchupBusy),
              onClick: (_e, cx) => runCatchupPlaybook(v, r, cx),
            });
          }
          return actionButton(t, {
            id: `sys-routine-chip-${c.id}`,
            label: c.label,
            variant: "secondary",
            onClick: () => steerRoutine(v, r, c.text),
          });
        })),
    )
    .child(div().text_size(ts.sub).text_color(t.muted).child(catchup
      ? `Run now asks ${owner} for its catch-up card. The other chips pre-fill Quick Dump; nothing is sent until you submit.`
      : `Pre-fills Quick Dump for ${owner}. Nothing is sent until you submit.`));
}

function renderPipeline(t, sc, r, nowMs, workspaces) {
  const ts = typeScale();
  const steps = routinePipelineSteps(r, nowMs, workspaces);
  return v_flex()
    .id("sys-routine-insp-pipe")
    .w_full()
    .children(steps.map((s, idx) => {
      const last = idx === steps.length - 1;
      const rail = v_flex()
        .w(12)
        .flex_none()
        .items_center()
        .pt(4)
        // Dither pipeline: hollow square nodes, the last step a solid ink square.
        .child(squareDot(last ? t.foreground : t.muted, { size: 7, hollow: !last }))
        .when(!last, (el) => el.child(div().w(1).flex_1().min_h(12).bg(t.border)));
      return h_flex()
        .id(`sys-routine-insp-step-${idx}`)
        .w_full()
        .gap(12)
        .items_stretch()
        .child(rail)
        .child(
          v_flex()
            .flex_1()
            .min_w(0)
            .gap(2)
            .pb(last ? 0 : 12)
            .child(div().text_size(ts.pill).font_semibold().text_color(t.muted).child(s.k.toUpperCase()))
            .child(div().text_size(s.code ? ts.code : ts.body).text_color(t.foreground).child(String(s.v))),
        );
    }));
}

function renderSlotPicker(v, t, r) {
  const ts = typeScale();
  const busy = v.system.presetPending.has(r.id);
  return h_flex()
    .id("sys-routine-insp-slots")
    .flex_wrap()
    .gap(4)
    .children(presetSlots(v.system.data).map((s) => {
      const on = s.id === r.slot;
      let chip = h_flex()
        .id(`sys-routine-insp-slot-${s.id}`)
        .min_h(28)
        .px(8)
        .items_center()
        .rounded(6)
        .bg(on ? t.foreground : t.raised);
      if (busy) chip = chip.opacity(0.55);
      else if (!on) {
        chip = chip.cursor_pointer().hover((st) => st.bg(t.hover || t.selected || t.raised)).on_click((_e, cx) => {
          if (cx && typeof cx.stop_propagation === "function") cx.stop_propagation();
          changePresetSlot(v, r.id, s.id, cx);
        });
      }
      return chip.child(div().text_size(ts.sub).font_semibold().text_color(on ? t.background : t.foreground).child(String(s.label)));
    }));
}

function renderFacts(v, t, r, nowMs) {
  const ts = typeScale();
  const facts = routineFacts(r, nowMs, v.workspaces || []);
  return v_flex()
    .id("sys-routine-insp-facts")
    .w_full()
    .children(facts.map((f) => {
      const value = v_flex().flex_1().min_w(0).gap(4);
      if (f.slots && presetSlots(v.system.data).length) value.child(renderSlotPicker(v, t, r));
      else value.child(div().text_size(ts.body).text_color(t.foreground).child(f.v || "—"));
      if (f.sub) value.child(div().text_size(ts.sub).text_color(t.muted).child(f.sub));
      return h_flex()
        .id(`sys-routine-fact-${f.id}`)
        .w_full()
        .py(8)
        .gap(12)
        .items_start()
        .border_t(1)
        .border_color(t.border)
        .child(div().w(88).flex_none().pt(2).text_size(ts.sub).font_semibold().text_color(t.muted).child(f.k))
        .child(value);
    }));
}

/** A left hairline rail (2px fill, not a box) beside code lines or a quote. */
function railBlock(t, children) {
  return h_flex()
    .w_full()
    .gap(12)
    .items_stretch()
    .child(div().w(2).flex_none().bg(t.border))
    .child(v_flex().flex_1().min_w(0).gap(2).children(children));
}

/** SKILL.md blocks rendered straight onto the page: no box, no inner scroll. */
export function renderProseBlocks(t, blocks) {
  const ts = typeScale();
  // PWA .routine-md: body ink on a readable measure.
  const body = semanticColors(t).body;
  const out = [];
  for (const [idx, blk] of (Array.isArray(blocks) ? blocks : []).slice(0, MAX_PROSE_BLOCKS).entries()) {
    if (!blk || typeof blk !== "object") continue;
    if (blk.type === "heading" && blk.text) {
      out.push(div().id(`sys-routine-md-${idx}`).pt(idx > 0 ? 8 : 0).text_size(blk.level === 1 ? ts.heading : ts.body).font_semibold().text_color(t.foreground).child(String(blk.text)));
    } else if (blk.type === "paragraph" && blk.text) {
      out.push(div().id(`sys-routine-md-${idx}`).max_w(620).text_size(ts.body).text_color(body).child(String(blk.text)));
    } else if (blk.type === "list" && Array.isArray(blk.items) && blk.items.length) {
      out.push(
        v_flex()
          .id(`sys-routine-md-${idx}`)
          .gap(4)
          .children(blk.items.map((entry, n) =>
            h_flex()
              .items_start()
              .gap(8)
              .child(div().flex_none().text_size(ts.body).text_color(t.muted).child(blk.ordered ? `${n + 1}.` : "•"))
              .child(div().flex_1().min_w(0).max_w(620).text_size(ts.body).text_color(body).child(String(entry))))),
      );
    } else if (blk.type === "code" && blk.code) {
      const lines = String(blk.code).split("\n").slice(0, MAX_CODE_LINES);
      out.push(div().id(`sys-routine-md-${idx}`).w_full().child(railBlock(t, lines.map((ln) => div().text_size(ts.code).text_color(t.foreground).child(ln.replace(/\t/g, "  ") || " ")))));
    } else if (blk.type === "quote" && blk.text) {
      out.push(div().id(`sys-routine-md-${idx}`).w_full().child(railBlock(t, [div().text_size(ts.body).text_color(t.muted).child(String(blk.text))])));
    }
  }
  return out;
}

function renderInstructions(v, t, r) {
  const ts = typeScale();
  const st = v.system.inspector;
  const root = v_flex().id("sys-routine-insp-instr").w_full().gap(8);
  const quiet = (text) => div().text_size(ts.body).text_color(t.muted).child(text);
  if (r.preset && r.kind === "watch") return root.child(eyebrow(t, "WHAT IT CHECKS")).child(quiet(r.subtitle));
  if (routineKind(r) === "watch") {
    return root
      .child(eyebrow(t, "WHAT IT CHECKS"))
      .child(div().text_size(ts.body).text_color(t.foreground).child(`${r.script_name || "Its watch script"} runs on schedule as a plain CLI check: 0 tokens on quiet runs, no model, no card.`))
      .child(quiet(r.on_change ? "Steer only hears from it when the output changes: that change becomes one event for the workspace." : "Each run that produces output becomes one event for the workspace."));
  }
  if (r.source === "snapshot") {
    const owner = workspaceLabel(r.owner, v.workspaces || []);
    return root
      .child(eyebrow(t, "WHAT IT CHECKS"))
      .when(Boolean(r.summary), (col) => col.child(div().id("sys-routine-insp-summary").text_size(ts.body).text_color(t.foreground).child(String(r.summary))))
      .child(quiet(`Its instructions live in ${owner}'s own account; Steer shows the snapshot ${owner} shares.`))
      .when(r.snapshot_stale === true, (col) => col.child(div().id("sys-routine-insp-stale").text_size(ts.body).text_color(semanticColors(t).alertWatch).child("Snapshot is stale: times may be out of date.")));
  }
  const d = st?.detail || null;
  const note = d?.skill_truncated === true ? "first 32 KB" : "";
  root.child(
    h_flex()
      .flex_wrap()
      .gap(8)
      .items_center()
      .child(eyebrow(t, "INSTRUCTIONS", `· ${r.skill || "skill"}/SKILL.md`))
      .when(Boolean(note), (row) => row.child(div().text_size(ts.pill).text_color(t.muted).child(note))),
  );
  if (!st || st.loading) return root.child(quiet("Loading instructions…"));
  if (st.error) {
    return root
      .child(quiet(st.error))
      .child(h_flex().child(actionButton(t, { id: "sys-routine-insp-retry", label: "Retry", icon: "refresh", variant: "secondary", onClick: (_e, cx) => loadRoutineDetail(v, cx) })));
  }
  if (!d || d.skill_status !== "ok" || typeof d.skill_markdown !== "string") {
    return root.child(
      v_flex()
        .id("sys-routine-insp-instr-empty")
        .gap(4)
        .child(quiet(d?.skill_status === "none" ? "No skill is attached to this routine." : "SKILL.md isn't readable on this host."))
        .child(div().text_size(ts.sub).text_color(t.dim || t.muted).child(isOnDemand(r) ? "The trigger and pipeline above still run as shown." : "The schedule and pipeline above still run as shown.")),
    );
  }
  if (d.skill_description) root.child(div().id("sys-routine-insp-desc").text_size(ts.body).text_color(t.muted).child(String(d.skill_description)));
  const blocks = renderProseBlocks(t, parseContextBlocks(d.skill_markdown));
  return root.child(v_flex().id("sys-routine-insp-prose").w_full().gap(8).children(blocks.length ? blocks : [quiet("SKILL.md is empty.")]));
}

/**
 * The editorial Routine Inspector, in place of the Playbooks view. Mission centres it in at most
 * DETAIL_MEASURE_PX (760px) of the System body (12px padding each side); the drawer runs full width.
 */
export function renderRoutineInspector(v, t, { surface = "drawer", nowMs = Date.now() } = {}) {
  const sc = semanticColors(t);
  const ts = typeScale();
  const r = inspectorRoutine(v);
  const width = Number(v.system.width) || (surface === "mission" ? Number(v.missionWidth) || 0 : 0);
  const inset = surface === "mission" && width > 24 ? detailInsetPx(width - 24, 0) : 0;
  const root = v_flex().id("sys-routine-insp").w_full().px(inset).gap(16);
  if (!r) {
    return root
      .child(h_flex().child(actionButton(t, { id: "sys-routine-insp-back", label: "← Back", variant: "subtle", onClick: (_e, cx) => closeRoutineInspector(v, cx) })))
      .child(div().text_size(ts.body).text_color(t.muted).child("This routine is no longer reported."));
  }
  root.child(renderHeader(v, t, sc, r));
  if (r.preset && r.status_line) {
    root.child(div().id("sys-routine-insp-status-line").text_size(ts.body).text_color(r.would_skip === false ? t.foreground : t.muted).child(String(r.status_line).slice(0, 200)));
  }
  const chips = r.preset ? null : renderChips(v, t, r);
  if (chips) root.child(chips);
  root
    .child(v_flex().w_full().gap(8).child(eyebrow(t, "PIPELINE")).child(renderPipeline(t, sc, r, nowMs, v.workspaces || [])))
    .child(v_flex().w_full().gap(4).child(eyebrow(t, "DETAILS")).child(renderFacts(v, t, r, nowMs)))
    .child(renderInstructions(v, t, r));
  return root;
}
