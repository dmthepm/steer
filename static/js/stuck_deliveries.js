// Live › Needs you: "N messages couldn't be delivered" expands in place.
//
// Each stuck message reads team · age, its subject, and a plain reason, with 1-tap Retry and Dismiss
// (12s Undo). The foot holds Retry all · Dismiss all. A message that has failed twice or more also gets
// `Ask System…`, which raises the contextual composer with { kind: "outbox", id }. Retry / Dismiss act in
// place (one obvious verb), so they never open the composer behind them.
//
// The list comes from /api/system held_deliveries[] (bounded, no prompt text). Per-delivery in-flight keys
// map to the token of the one action holding them and are released the moment the POST settles.
// D496: a Retry waits in the shared 12s Undo window (undo.js). Its ids, frozen at the tap, are hidden by id
// (stuckPending) through every poll; Undo or a failure un-hides them against whatever the latest read shows.

const stuckBusy = new Map();
const stuckPending = new Map();
const STUCK_ID_RE = /^[1-9][0-9]{0,15}$/;

function _stuckRows(data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const list = data && Array.isArray(data.held_deliveries) ? data.held_deliveries : [];
  return list.filter(r => r && STUCK_ID_RE.test(String(r.id)) && !stuckPending.has(String(r.id)));
}

function _stuckAge(sec) {
  const s = Math.max(0, Number(sec) || 0);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

function _stuckRowHtml(r) {
  const id = String(r.id);
  const owner = String(r.owner || "");
  const team = owner && typeof ownerChipHtml === "function" ? ownerChipHtml(owner, "stuck-team") : "";
  const subj = String(r.subject_preview || "").trim() || (r.code ? `Card ${r.code}` : "A message");
  const busy = k => (stuckBusy.has(`${k}:${id}`) ? " disabled" : "");
  const who = typeof ctxAskLabel === "function" ? ctxAskLabel() : "System";
  const ask = Number(r.attempts) >= 2
    ? `<button class="stuck-btn is-ask" type="button" data-ctx-kind="outbox" data-ctx-id="${esc(id)}" data-ctx-label="${esc(`${subj.slice(0, 40)} · keeps failing`)}"
        aria-label="${esc(`Ask ${who} about ${subj}`)}">Ask ${esc(who)}…</button>` : "";
  return `<li class="stuck-row" data-stuck-id="${esc(id)}">
      <div class="stuck-meta">${team}<span class="stuck-age">${esc(_stuckAge(r.age_s))}</span></div>
      <div class="stuck-subj">${esc(subj)}</div>
      <div class="stuck-reason">${esc(String(r.reason || ""))}</div>
      <div class="stuck-acts">
        <button class="stuck-btn" type="button" data-stuck-act="retry" data-stuck-id="${esc(id)}"${busy("retry")}>Retry</button>
        <button class="stuck-btn" type="button" data-stuck-act="dismiss" data-stuck-id="${esc(id)}"${busy("dismiss")}>Dismiss</button>
        ${ask}
      </div>
    </li>`;
}

/** The inline list under the alert pills, or "" while folded / empty. */
function stuckDeliveriesHtml(expanded = false) {
  const rows = _stuckRows();
  if (!expanded || !rows.length) return "";
  const all = k => (stuckBusy.has(k) ? " disabled" : "");
  return `<section class="stuck-list" id="sysStuckList" aria-label="Messages that couldn't be delivered">
      <ul>${rows.map(_stuckRowHtml).join("")}</ul>
      <div class="stuck-foot">
        <button class="stuck-btn" type="button" data-stuck-act="retry-all"${all("retry-all")}>Retry all (${rows.length})</button>
        <button class="stuck-btn" type="button" data-stuck-act="dismiss-all"${all("dismiss-all")}>Dismiss all (${rows.length})</button>
      </div>
    </section>`;
}

function _stuckRerender(focusSel = "") {
  if (typeof renderSystemPage === "function" && typeof lastSystemData !== "undefined" && lastSystemData) renderSystemPage(lastSystemData);
  const el = focusSel ? document.querySelector(focusSel) : null;
  if (el) try { el.focus({ preventScroll: true }); } catch (_) {}
}

/** Optimistically drop rows from the cached list (the next /api/system read is the truth). */
function _stuckDrop(ids) {
  const data = typeof lastSystemData !== "undefined" ? lastSystemData : null;
  if (!data || !Array.isArray(data.held_deliveries)) return;
  const gone = new Set(ids.map(String));
  data.held_deliveries = data.held_deliveries.filter(r => !gone.has(String(r && r.id)));
}

async function _stuckPost(path, body = {}) {
  const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), keepalive: true });
  let data = {};
  try { data = (await res.json()) || {}; } catch (_) {}
  return { status: res.status, ok: res.ok, data };
}

function _stuckRefresh() {
  // Non-blocking: re-read /api/system and repaint an open sheet. Never holds an in-flight key.
  if (typeof refreshSystemDot !== "function") return;
  refreshSystemDot().then(d => {
    const page = document.getElementById("sysPage");
    if (d && page && page.classList.contains("open") && typeof renderSystemPage === "function") renderSystemPage(d);
  });
}

async function runStuckAction(act, id = "") {
  const one = act === "retry" || act === "dismiss";
  if (one && !STUCK_ID_RE.test(String(id))) return false;
  if (!one && act !== "retry-all" && act !== "dismiss-all") return false;
  const key = one ? `${act}:${id}` : act;
  if (stuckBusy.has(key)) return false;
  const tok = {}, free = () => stuckBusy.get(key) === tok && stuckBusy.delete(key);
  if (!act.startsWith("retry")) {
    stuckBusy.set(key, tok);
    _stuckRerender();
    return _stuckSend(act, id, one, free);
  }
  // Exactly the rows on screen at the tap: one that turns up stuck during the window is not part of it.
  const ids = one ? [String(id)] : _stuckRows().map(r => String(r.id));
  if (!ids.length) return false;
  stuckBusy.set(key, tok);
  const show = () => { for (const i of ids) if (stuckPending.get(i) === tok) stuckPending.delete(i); };
  for (const i of ids) stuckPending.set(i, tok);
  _stuckRerender();
  const back = res => { free(); show(); _stuckRerender(); return res; };
  return new Promise(done => scheduleUndoable(ids.length === 1 ? "Retrying 1 message" : `Retrying ${ids.length} messages`, {
    onUndo: () => done(back(false)),
    onDrop: () => { free(); show(); done(false); },
    onCommit: async live => {
      const ok = await _stuckSend(act, id, one, free, ids, live);
      if (!live()) { show(); return done(false); }  // a stale answer still releases this tap's own rows
      done(back(ok));
    },
  }));
}

// live(): the tap's sign-in (undo.js). An answer heard after a change touches nothing on the page.
async function _stuckSend(act, id, one, free, ids = null, live = () => true) {
  let res = null;
  try {
    res = await _stuckPost(one ? `/api/deliveries/${id}/${act}` : `/api/deliveries/${act}`, ids && !one ? { ids: ids.map(Number) } : {});
  } catch (_) {
    res = null;
  } finally {
    free();
  }
  if (!live()) return false;
  if (!res) {
    undoNote("Offline — try again when you're back", 3500);
    _stuckRerender();
    return false;
  }
  if (res.status === 404 && one) {
    _stuckDrop([id]); // already handled elsewhere
  } else if (!res.ok || (ids && !(res.data.ok === true && (one ? res.data.id === Number(id) : typeof res.data.count === "number")))) {
    // A retry counts only on Steer's own acknowledgement; anything else (an HTML 200, a 500) keeps the rows.
    undoNote(res.data.error ? `Couldn't ${act.replace("-all", " all")}: ${res.data.error}` : "Something went wrong", 4000);
    _stuckRerender();
    return false;
  } else if (ids) {
    _stuckDrop(ids);  // only the ids this tap retried
  } else {
    const done = Array.isArray(res.data.ids) ? res.data.ids : (one ? [Number(id)] : []);
    const token = String(res.data.undo_token || "");
    _stuckDrop(done);
    const label = done.length === 1 ? "Message dismissed" : `${done.length} messages dismissed`;
    if (done.length && token && typeof showUndoToast === "function") {
      showUndoToast(label, async () => {
        const back = await _stuckPost(one ? `/api/deliveries/${done[0]}/undismiss` : "/api/deliveries/undismiss-all",
          one ? { undo_token: token } : { ids: done, undo_token: token }).catch(() => null);
        if (!back || !back.ok) toast("Too late to undo");
        _stuckRefresh();
      }, UNDO_WINDOW_MS);
    } else if (done.length) {
      toast(label);
    }
  }
  if (!_stuckRows().length && typeof openSystemTiles !== "undefined") openSystemTiles.delete("needs:stuck-deliveries");
  _stuckRerender();
  _stuckRefresh();
  return true;
}

if (typeof document !== "undefined" && typeof document.addEventListener === "function") {
  document.addEventListener("click", ev => {
    const t = ev.target && typeof ev.target.closest === "function" ? ev.target : null;
    if (!t) return;
    const b = t.closest("[data-stuck-act]");
    if (!b || b.disabled) return;
    ev.preventDefault();
    ev.stopPropagation();
    runStuckAction(b.dataset.stuckAct, b.dataset.stuckId || "");
  });
}
