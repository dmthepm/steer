// Live › Needs you: "N messages couldn't be delivered" expands in place.
//
// Each stuck message reads team · age, its subject, and a plain reason, with 1-tap Retry and Dismiss
// (6s Undo). The foot holds Retry all · Dismiss all. A message that has failed twice or more also gets
// `Ask System…`, which raises the contextual composer with { kind: "outbox", id }. Retry / Dismiss act in
// place (one obvious verb), so they never open the composer behind them.
//
// The list comes from /api/system held_deliveries[] (bounded, no prompt text). Per-delivery in-flight keys
// live in a Set and are released in `finally` the moment the POST settles, before the non-blocking refresh.

const stuckBusy = new Set();
const STUCK_ID_RE = /^[1-9][0-9]{0,15}$/;

function _stuckRows(data = typeof lastSystemData !== "undefined" ? lastSystemData : null) {
  const list = data && Array.isArray(data.held_deliveries) ? data.held_deliveries : [];
  return list.filter(r => r && STUCK_ID_RE.test(String(r.id)));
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
  try { data = await res.json(); } catch (_) {}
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
  stuckBusy.add(key);
  if (act.startsWith("retry")) {
    // D496: a retry re-sends at once, so it waits in the shared 6s Undo window (undo.js); Undo puts the rows back.
    const data = typeof lastSystemData !== "undefined" ? lastSystemData : null, before = data && data.held_deliveries;
    const n = one ? 1 : _stuckRows().length;
    _stuckDrop(one ? [id] : _stuckRows().map(r => r.id));
    _stuckRerender();
    return new Promise(done => scheduleUndoable(n === 1 ? "Retrying 1 message" : `Retrying ${n} messages`, {
      onUndo: () => { stuckBusy.delete(key); if (before) data.held_deliveries = before; _stuckRerender(); done(false); },
      onDrop: () => { stuckBusy.delete(key); done(false); },
      onCommit: async () => {
        const ok = await _stuckSend(act, id, one, key);
        if (!ok && before) { data.held_deliveries = before; _stuckRerender(); }  // nothing was retried: the rows stay
        done(ok);
      },
    }));
  }
  _stuckRerender();
  return _stuckSend(act, id, one, key);
}

async function _stuckSend(act, id, one, key) {
  let res = null;
  try {
    res = await _stuckPost(one ? `/api/deliveries/${id}/${act}` : `/api/deliveries/${act}`);
  } catch (_) {
    res = null;
  } finally {
    stuckBusy.delete(key);
  }
  if (!res) {
    toast("Offline — try again when you're back", null, 3500);
    _stuckRerender();
    return false;
  }
  if (res.status === 404 && one) {
    _stuckDrop([id]); // already handled elsewhere
  } else if (!res.ok) {
    toast(res.data.error ? `Couldn't ${act.replace("-all", " all")}: ${res.data.error}` : "Something went wrong", null, 4000);
    _stuckRerender();
    return false;
  } else if (act.startsWith("retry")) {
    _stuckDrop(one ? [id] : _stuckRows().map(r => r.id));
  } else {
    const ids = Array.isArray(res.data.ids) ? res.data.ids : (one ? [Number(id)] : []);
    const token = String(res.data.undo_token || "");
    _stuckDrop(ids);
    const label = ids.length === 1 ? "Message dismissed" : `${ids.length} messages dismissed`;
    if (ids.length && token && typeof showUndoToast === "function") {
      showUndoToast(label, async () => {
        const back = await _stuckPost(one ? `/api/deliveries/${ids[0]}/undismiss` : "/api/deliveries/undismiss-all",
          one ? { undo_token: token } : { ids, undo_token: token }).catch(() => null);
        if (!back || !back.ok) toast("Too late to undo");
        _stuckRefresh();
      }, UNDO_WINDOW_MS);
    } else if (ids.length) {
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
